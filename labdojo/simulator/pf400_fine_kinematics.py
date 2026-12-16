"""Fine-manipulation kinematics, labware profiles, and physics kernel for Brooks PreciseFlex 400.

This module extends the existing ``arm_motion.py`` geometric primitives (``ArmGeometry``, ``Box``,
``PreciseFlexMotion``, ``MotionBlocked``) without modifying legacy simplified ``move_plate``
routing or replay behavior.

Coordinate convention matches ``arm_motion.py`` (Y-up scene coordinates):
- Positive native yaw rotates from scene +X toward scene -Z.
- All six concrete PF400 arm variants are modeled explicitly in ``ARM_VARIANTS``:
  standard arm (225 + 210 mm, 579 mm reach) ``pf400_z400``, ``pf400_z750``, ``pf400_z1160``;
  extended arm (302 + 289 mm, 734 mm reach) ``pf400_ext_z400``, ``pf400_ext_z750``, ``pf400_ext_z1160``.
- The 5th-axis linear rail (1000 / 1500 / 2000 mm stroke, 750 mm/s, +/-0.05 mm) is an orthogonal
  optional base capability controlled via ``rail_stroke_mm: float | None = None`` and ``rail_mm``,
  composable with any of the six PF400 arm variants.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from math import acos, atan2, ceil, cos, degrees, dist, hypot, isfinite, pi, radians, sin
from typing import Any

from labdojo.simulator.arm_motion import (
    EPS,
    GEOMETRIES,
    PF400_PLATE_TCP_OFFSET_M,
    SAMPLE_SPACING_M,
    SBS_PLATE_SIZE_M,
    SHOULDER_CLEARANCE_RAD,
    ArmGeometry,
    Box,
    MotionBlocked,
    PreciseFlexMotion,
    angle_near,
)
from labdojo.simulator import plate_devices


_PF400_REV_C = "Brooks PreciseFlex 400 User Manual 615287 Rev. C (2025-08), Appendix B / System Dimensions"
_PF400_REV_D = "Brooks PreciseFlex 400 Rev D User Manual 658057 Rev. B (2026-08), pp. 25, 43, 62"
_PF400_STROKES = "docs/evidence/pf400_stroke_dimensions.md"

PARAMETERS: dict[str, dict[str, Any]] = {
    "pf400.z_strokes_mm": {
        "choices": (400.0, 750.0, 1160.0),
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and {_PF400_REV_D}: J1 Z travel options 400, 750, and 1160 mm",
        "affects": "PF400 不同立柱型号的 J1 竖直行程上限",
    },
    "pf400.standard_upper_mm": {
        "value": 225.0,
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}, p. 40: standard inner link length 225 mm",
        "affects": "标准臂 PF400 内臂连杆长度与正逆运动学",
    },
    "pf400.standard_forearm_mm": {
        "value": 210.0,
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}, p. 40: standard outer link length 210 mm",
        "affects": "标准臂 PF400 外臂连杆长度与正逆运动学",
    },
    "pf400.extended_upper_mm": {
        "value": 302.0,
        "unit": "mm",
        "evidence": "measured",
        "source": f"PyLabRobot PF400 extended arm geometry ({_PF400_STROKES}): inner link 302 mm",
        "affects": "加长臂 pf400_ext_z1160 内臂连杆长度与可达半径",
    },
    "pf400.extended_forearm_mm": {
        "value": 289.0,
        "unit": "mm",
        "evidence": "measured",
        "source": f"PyLabRobot PF400 extended arm geometry ({_PF400_STROKES}): outer link 289 mm",
        "affects": "加长臂 pf400_ext_z1160 外臂连杆长度与可达半径",
    },
    "pf400.tool_offset_mm": {
        "value": 144.0,
        "unit": "mm",
        "evidence": "measured",
        "source": f"arm_motion.py and {_PF400_STROKES}: wrist-to-TCP horizontal offset 144 mm (225 + 210 + 144 = 579 mm)",
        "affects": "腕轴到夹爪工具中心点 TCP 的水平偏置距离",
    },
    "pf400.j2_limit_deg": {
        "value": 90.0,
        "unit": "deg",
        "evidence": "measured",
        "source": f"{_PF400_STROKES}: tightened from manual +/-93 deg to +/-90 deg to preserve >= 10 mm column clearance",
        "affects": "PF400 标准/加长臂 J2 肩关节限位",
    },
    "pf400.j2_legacy_limit_deg": {
        "value": 80.0,
        "unit": "deg",
        "evidence": "measured",
        "source": f"arm_motion.py SHOULDER_CLEARANCE_RAD ({_PF400_STROKES}): +/-80 deg for legacy CHEM-178 column clearance",
        "affects": "旧版几何套 J2 肩关节兼容限位",
    },
    "pf400.j3_limit_deg": {
        "value": 168.0,
        "unit": "deg",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and {_PF400_REV_D}: J3 elbow range +/-168 deg (12 to 348 deg)",
        "affects": "PF400 J3 肘关节限位",
    },
    "pf400.j4_limit_deg": {
        "value": 960.0,
        "unit": "deg",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and {_PF400_REV_D}: servo gripper J4 wrist rotation +/-960 deg",
        "affects": "PF400 J4 腕部连续旋转限位",
    },
    "pf400.max_payload_g": {
        "value": 500.0,
        "unit": "g",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}: maximum rated payload 500 g with servo gripper",
        "affects": "单次抓举耗材与液体的总质量上限",
    },
    "pf400.repeatability_mm": {
        "value": 0.09,
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}: nominal XY/Z repeatability +/-0.09 mm",
        "affects": "PF400 机械臂定位重复精度规格",
    },
    "pf400.grip_close_force_range_n": {
        "range": (2.0, 23.0),
        "unit": "N",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}: servo gripper programmable closing grip force 2 to 23 N",
        "affects": "夹爪闭合夹持力的合法编程范围",
    },
    "pf400.grip_open_force_range_n": {
        "range": (2.0, 10.0),
        "unit": "N",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}: servo gripper programmable opening force 2 to 10 N",
        "affects": "夹爪张开推力的合法编程范围",
    },
    "pf400.jaw_min_width_mm": {
        "value": 6.0,
        "unit": "mm",
        "evidence": "assumption",
        "source": "Minimum programmable servo-gripper finger gap for narrow tubes and caps",
        "affects": "夹爪可编程最小开度下限",
    },
    "pf400.jaw_max_width_mm": {
        "value": 138.0,
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C}: servo gripper finger travel accommodating 127.76 mm ANSI/SLAS long-side gripping plus clearance",
        "affects": "夹爪可编程最大开度上限",
    },
    "pf400.max_tcp_speed_mm_s": {
        "value": 500.0,
        "unit": "mm/s",
        "evidence": "spec",
        "source": "labdojo/transport_assets.toml rail_arm.specifications.arm_tcp_speed_mm_s: nominal 500 mm/s TCP speed",
        "affects": "fine_ops 轨迹运动耗时估算的满速 TCP 基准速率",
    },
    "pf400.max_accel_g": {
        "value": 1.5,
        "unit": "g",
        "evidence": "assumption",
        "source": "Upper bound on programmable fine_ops acceleration parameter in units of standard gravity",
        "affects": "fine_ops 加速度参数上限与洒液判定归一化基准",
    },
    "pf400.rail_strokes_mm": {
        "choices": (1000.0, 1500.0, 2000.0),
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and transport_assets.toml rail_arm: 5th-axis linear rail strokes 1.0, 1.5, and 2.0 m",
        "affects": "可选第 5 轴直线导轨底座的合法行程档位",
    },
    "pf400.rail_max_speed_mm_s": {
        "value": 750.0,
        "unit": "mm/s",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and transport_assets.toml rail_arm: linear rail maximum speed 750 mm/s",
        "affects": "可选第 5 轴滑台移动耗时上限",
    },
    "pf400.rail_repeatability_mm": {
        "value": 0.05,
        "unit": "mm",
        "evidence": "spec",
        "source": f"{_PF400_REV_C} and transport_assets.toml rail_arm: linear rail repeatability +/-0.05 mm",
        "affects": "可选第 5 轴滑台重复定位精度规格",
    },
    "pf400.encoder_width_tolerance_mm": {
        "value": 1.5,
        "unit": "mm",
        "evidence": "assumption",
        "source": "Servo gripper encoder tolerance on measured_width_mm used to detect empty grasps and dropped carriers",
        "affects": "夹爪编码器宽度回读判定抓空或掉件的容差阈值",
    },
    "pf400.tray_side_clearance_mm": {
        "value": 2.0,
        "unit": "mm",
        "evidence": "assumption",
        "source": "Minimum radial finger clearance margin inside recessed instrument trays and nests",
        "affects": "托盘或深槽内开合夹爪时的侧缘安全净空",
    },
    "pf400.transit_safe_speed_pct": {
        "value": 50.0,
        "unit": "%",
        "evidence": "assumption",
        "source": "Safe speed ceiling for open unlidded unsealed liquid microplates before transit splash occurs",
        "affects": "搬运开盖未封膜液体板时不触发洒液的安全速度上限",
    },
    "pf400.transit_safe_accel_g": {
        "value": 0.4,
        "unit": "g",
        "evidence": "assumption",
        "source": "Safe acceleration ceiling for open unlidded unsealed liquid microplates before transit splash occurs",
        "affects": "搬运开盖未封膜液体板时不触发洒液的安全加速度上限",
    },
    "pf400.transit_splash_max_fraction": {
        "value": 0.08,
        "unit": "1",
        "evidence": "assumption",
        "source": "Upper bound on deterministic liquid fraction spilled per high-speed transit of an open unlidded plate",
        "affects": "超速搬运开盖液体板时的最大确定性洒液比例",
    },
    "pf400.transit_crosstalk_fraction": {
        "value": 0.15,
        "unit": "1",
        "evidence": "assumption",
        "source": "Fraction of transit-spilled liquid treated as cross-well contamination risk on an open unlidded plate",
        "affects": "搬运洒液后邻孔交叉污染风险量的估算比例",
    },
}


def _param(name: str) -> Any:
    entry = PARAMETERS[name]
    if "value" in entry:
        return entry["value"]
    if "range" in entry:
        return entry["range"]
    return entry["choices"]


def _req_finite(value: Any, name: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    val = float(value)
    if minimum is not None and val < minimum - EPS:
        raise ValueError(f"{name}={val} is below minimum {minimum}")
    if maximum is not None and val > maximum + EPS:
        raise ValueError(f"{name}={val} exceeds maximum {maximum}")
    return val


# ---------------------------------------------------------------------------
# 1. PF400 Hardware Variant Specifications (6 concrete arm models + orthogonal rail)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ArmVariantSpec:
    asset_id: str
    geometry_name: str
    z_stroke_mm: float
    column_height_mm: float
    upper_mm: float
    forearm_mm: float
    tool_mm: float
    horizontal_reach_mm: float
    j2_limit_deg: float
    j3_limit_deg: float
    j4_limit_deg: float
    max_payload_g: float
    repeatability_mm: float


@dataclass(frozen=True)
class LinearRailSpec:
    stroke_mm: float
    max_speed_mm_s: float
    repeatability_mm: float


RAIL_STROKES_MM: tuple[float, ...] = tuple(_param("pf400.rail_strokes_mm"))
RAIL_MAX_SPEED_MM_S: float = float(_param("pf400.rail_max_speed_mm_s"))
RAIL_REPEATABILITY_MM: float = float(_param("pf400.rail_repeatability_mm"))


def resolve_rail_spec(rail_stroke_mm: float | None) -> LinearRailSpec | None:
    """Resolve optional 5th-axis linear rail specification (orthogonal to arm variant)."""
    if rail_stroke_mm is None:
        return None
    stroke = _req_finite(rail_stroke_mm, "rail_stroke_mm")
    if stroke not in RAIL_STROKES_MM:
        raise ValueError(f"Unsupported rail_stroke_mm={stroke}; expected one of {RAIL_STROKES_MM}")
    return LinearRailSpec(
        stroke_mm=stroke,
        max_speed_mm_s=RAIL_MAX_SPEED_MM_S,
        repeatability_mm=RAIL_REPEATABILITY_MM,
    )


def _std_variant(asset_id: str, z_stroke_mm: float, column_height_mm: float) -> ArmVariantSpec:
    return ArmVariantSpec(
        asset_id=asset_id,
        geometry_name="pf400_standard",
        z_stroke_mm=z_stroke_mm,
        column_height_mm=column_height_mm,
        upper_mm=_param("pf400.standard_upper_mm"),
        forearm_mm=_param("pf400.standard_forearm_mm"),
        tool_mm=_param("pf400.tool_offset_mm"),
        horizontal_reach_mm=579.0,
        j2_limit_deg=_param("pf400.j2_limit_deg"),
        j3_limit_deg=_param("pf400.j3_limit_deg"),
        j4_limit_deg=_param("pf400.j4_limit_deg"),
        max_payload_g=_param("pf400.max_payload_g"),
        repeatability_mm=_param("pf400.repeatability_mm"),
    )


def _ext_variant(asset_id: str, z_stroke_mm: float, column_height_mm: float) -> ArmVariantSpec:
    return ArmVariantSpec(
        asset_id=asset_id,
        geometry_name="pf400_extended",
        z_stroke_mm=z_stroke_mm,
        column_height_mm=column_height_mm,
        upper_mm=_param("pf400.extended_upper_mm"),
        forearm_mm=_param("pf400.extended_forearm_mm"),
        tool_mm=_param("pf400.tool_offset_mm"),
        horizontal_reach_mm=734.0,
        j2_limit_deg=_param("pf400.j2_limit_deg"),
        j3_limit_deg=_param("pf400.j3_limit_deg"),
        j4_limit_deg=_param("pf400.j4_limit_deg"),
        max_payload_g=_param("pf400.max_payload_g"),
        repeatability_mm=_param("pf400.repeatability_mm"),
    )


ARM_VARIANTS: dict[str, ArmVariantSpec] = {
    "pf400_z400": _std_variant("pf400_z400", 400.0, 679.0),
    "pf400_z750": _std_variant("pf400_z750", 750.0, 1029.0),
    "pf400_z1160": _std_variant("pf400_z1160", 1160.0, 1439.0),
    "pf400_ext_z400": _ext_variant("pf400_ext_z400", 400.0, 679.0),
    "pf400_ext_z750": _ext_variant("pf400_ext_z750", 750.0, 1029.0),
    "pf400_ext_z1160": _ext_variant("pf400_ext_z1160", 1160.0, 1439.0),
}


def resolve_variant(asset: str | ArmVariantSpec) -> ArmVariantSpec:
    """Resolve an asset name or ``ArmVariantSpec`` to one of the 6 registered concrete PF400 variants."""
    if isinstance(asset, ArmVariantSpec):
        return asset
    if not isinstance(asset, str) or asset not in ARM_VARIANTS:
        raise ValueError(f"Unknown PF400 variant {asset!r}; expected one of {tuple(ARM_VARIANTS)}")
    return ARM_VARIANTS[asset]


# ---------------------------------------------------------------------------
# 2. Multi-Labware Profiles and Dynamic Bounding Boxes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LabwareProfile:
    name: str
    size_m: tuple[float, float, float]  # (length_x_m, height_y_m, width_z_m)
    short_side_grip_width_mm: float
    long_side_grip_width_mm: float | None
    grip_width_tolerance_mm: float
    valid_grip_height_range_mm: tuple[float, float]
    default_grip_height_mm: float
    min_safe_force_n: float
    max_safe_force_n: float
    empty_mass_g: float
    max_liquid_mass_g: float
    supports_lid: bool = False
    is_lid: bool = False
    default_approach: str = "vertical"

    def target_grip_width_mm(self, grip_side: str = "short") -> float:
        if grip_side == "short":
            return self.short_side_grip_width_mm
        if grip_side == "long":
            if self.long_side_grip_width_mm is None:
                raise ValueError(f"Labware {self.name!r} does not support long-side gripping")
            return self.long_side_grip_width_mm
        raise ValueError(f"grip_side must be 'short' or 'long', got {grip_side!r}")


LABWARE_PROFILES: dict[str, LabwareProfile] = {
    "microplate_96": LabwareProfile(
        name="microplate_96",
        size_m=SBS_PLATE_SIZE_M,
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.0,
        valid_grip_height_range_mm=(6.0, 24.0),
        default_grip_height_mm=10.0,
        min_safe_force_n=5.0,
        max_safe_force_n=18.0,
        empty_mass_g=42.0,
        max_liquid_mass_g=35.0,
        supports_lid=True,
    ),
    "deep_well_plate_96": LabwareProfile(
        name="deep_well_plate_96",
        size_m=(0.12776, 0.04410, 0.08548),
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.0,
        valid_grip_height_range_mm=(10.0, 42.0),
        default_grip_height_mm=22.0,
        min_safe_force_n=7.0,
        max_safe_force_n=21.0,
        empty_mass_g=85.0,
        max_liquid_mass_g=200.0,
        supports_lid=True,
    ),
    "lidded_microplate_96": LabwareProfile(
        name="lidded_microplate_96",
        size_m=(0.12776, 0.01750, 0.08548),
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.0,
        valid_grip_height_range_mm=(6.0, 25.0),
        default_grip_height_mm=11.0,
        min_safe_force_n=5.0,
        max_safe_force_n=16.0,
        empty_mass_g=56.0,
        max_liquid_mass_g=35.0,
        supports_lid=True,
    ),
    "plate_lid": LabwareProfile(
        name="plate_lid",
        size_m=(0.12776, 0.00800, 0.08548),
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.0,
        valid_grip_height_range_mm=(8.0, 22.0),
        default_grip_height_mm=14.0,
        min_safe_force_n=3.0,
        max_safe_force_n=10.0,
        empty_mass_g=14.0,
        max_liquid_mass_g=0.0,
        is_lid=True,
    ),
    "tube_rack": LabwareProfile(
        name="tube_rack",
        size_m=(0.12776, 0.04800, 0.08548),
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.5,
        valid_grip_height_range_mm=(12.0, 46.0),
        default_grip_height_mm=26.0,
        min_safe_force_n=8.0,
        max_safe_force_n=22.0,
        empty_mass_g=145.0,
        max_liquid_mass_g=180.0,
    ),
    "vial_rack": LabwareProfile(
        name="vial_rack",
        size_m=(0.12776, 0.03600, 0.08548),
        short_side_grip_width_mm=85.5,
        long_side_grip_width_mm=127.8,
        grip_width_tolerance_mm=2.5,
        valid_grip_height_range_mm=(10.0, 34.0),
        default_grip_height_mm=20.0,
        min_safe_force_n=7.0,
        max_safe_force_n=21.0,
        empty_mass_g=130.0,
        max_liquid_mass_g=120.0,
    ),
    "screw_cap_tube": LabwareProfile(
        name="screw_cap_tube",
        size_m=(0.01600, 0.04600, 0.01600),
        short_side_grip_width_mm=16.0,
        long_side_grip_width_mm=16.0,
        grip_width_tolerance_mm=1.5,
        valid_grip_height_range_mm=(12.0, 42.0),
        default_grip_height_mm=28.0,
        min_safe_force_n=4.0,
        max_safe_force_n=14.0,
        empty_mass_g=12.0,
        max_liquid_mass_g=5.0,
    ),
}


def resolve_labware_profile(labware: str | LabwareProfile) -> LabwareProfile:
    if isinstance(labware, LabwareProfile):
        return labware
    if not isinstance(labware, str) or labware not in LABWARE_PROFILES:
        raise ValueError(f"Unknown labware profile {labware!r}; expected one of {tuple(LABWARE_PROFILES)}")
    return LABWARE_PROFILES[labware]


def carrying_tool_box_for_labware(
    geometry: ArmGeometry,
    profile: LabwareProfile,
    *,
    grip_side: str = "short",
) -> Box:
    """Build a dynamic carrying bounding box in TCP-local coordinates for the held labware."""
    length_m, height_m, width_m = profile.size_m
    if grip_side == "short":
        half_u = max(abs(geometry.tool_box.lower[0]), abs(geometry.tool_box.upper[0]), width_m / 2.0)
        span_v = length_m
    elif grip_side == "long":
        half_u = max(abs(geometry.tool_box.lower[0]), abs(geometry.tool_box.upper[0]), length_m / 2.0)
        span_v = width_m
    else:
        raise ValueError(f"grip_side must be 'short' or 'long', got {grip_side!r}")
    grip_y_m = (profile.default_grip_height_mm / 1000.0) + geometry.pad_drop_m
    low_y = min(geometry.tool_box.lower[1], -grip_y_m)
    high_y = max(geometry.tool_box.upper[1], height_m - grip_y_m)
    low_v = min(geometry.tool_box.lower[2], -span_v / 2.0)
    high_v = max(geometry.tool_box.upper[2], span_v / 2.0)
    return Box(f"gripper+{profile.name}", (-half_u, low_y, low_v), (half_u, high_y, high_v))


def geometry_for_variant(
    asset: str | ArmVariantSpec,
    *,
    legacy_j2_limit: bool = False,
    labware: str | LabwareProfile | None = None,
    grip_side: str = "short",
    gripper_yaw_deg: float = 0.0,
    plate_yaw_deg: float = 0.0,
) -> ArmGeometry:
    """Return an ``ArmGeometry`` configured for a specific PF400 variant and optional held labware."""
    spec = resolve_variant(asset)
    base = GEOMETRIES[spec.geometry_name]
    col_lo = base.column.lower
    col_hi = (base.column.upper[0], spec.column_height_mm / 1000.0, base.column.upper[2])
    j2_rad = SHOULDER_CLEARANCE_RAD if legacy_j2_limit else radians(spec.j2_limit_deg)
    geom = replace(
        base,
        lift_window_m=(0.0, spec.z_stroke_mm / 1000.0),
        column=Box(base.column.name, col_lo, col_hi),
        j2_limit_rad=j2_rad,
        j3_limit_rad=radians(spec.j3_limit_deg),
        tool_heading_rad=radians(gripper_yaw_deg),
        plate_yaw_rad=radians(plate_yaw_deg),
    )
    if labware is not None:
        profile = resolve_labware_profile(labware)
        cbox = carrying_tool_box_for_labware(geom, profile, grip_side=grip_side)
        grip_h = (profile.default_grip_height_mm / 1000.0) + geom.pad_drop_m
        geom = replace(
            geom,
            plate_size_m=profile.size_m,
            carrying_tool_box=cbox,
            grip_height_m=grip_h,
        )
    return geom


# ---------------------------------------------------------------------------
# 3. Forward and Inverse Kinematics (with variable yaw, elbow_sign, rail_mm)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FKResult:
    tcp_m: tuple[float, float, float]
    plate_m: tuple[float, float, float]
    wrist_m: tuple[float, float, float]
    elbow_m: tuple[float, float, float]
    effective_base_m: tuple[float, float, float]
    gripper_yaw_deg: float
    joints: tuple[float, float, float, float]
    rail_mm: float


def _normalize_rail_axis(rail_axis: Sequence[float]) -> tuple[float, float, float]:
    if len(rail_axis) != 3:
        raise ValueError("rail_axis must be a 3-vector (x, y, z)")
    ax, ay, az = (_req_finite(v, "rail_axis") for v in rail_axis)
    norm = hypot(ax, hypot(ay, az))
    if norm <= EPS:
        raise ValueError("rail_axis must be non-zero")
    return (ax / norm, ay / norm, az / norm)


def _validate_rail_mm(
    rail_mm: float,
    rail_stroke_mm: float | None = None,
) -> float:
    rmm = _req_finite(rail_mm, "rail_mm")
    rail_spec = resolve_rail_spec(rail_stroke_mm)
    if rail_spec is None:
        if abs(rmm) > EPS:
            raise MotionBlocked(f"No 5th-axis linear rail mounted (rail_stroke_mm=None, got rail_mm={rmm})")
        return 0.0
    if not -EPS <= rmm <= rail_spec.stroke_mm + EPS:
        raise MotionBlocked(f"rail_mm={rmm} outside rail stroke [0.0, {rail_spec.stroke_mm}]")
    return min(rail_spec.stroke_mm, max(0.0, rmm))


def effective_base_m(
    base_m: Sequence[float],
    rail_mm: float = 0.0,
    rail_axis: Sequence[float] = (1.0, 0.0, 0.0),
) -> tuple[float, float, float]:
    bx, by, bz = (_req_finite(v, "base_m") for v in base_m)
    ax, ay, az = _normalize_rail_axis(rail_axis)
    shift_m = rail_mm / 1000.0
    return (bx + shift_m * ax, by + shift_m * ay, bz + shift_m * az)


def forward_kinematics(
    joints: Sequence[float],
    *,
    variant: str | ArmVariantSpec = "pf400_z400",
    base_m: Sequence[float] = (0.0, 0.0, 0.0),
    base_yaw_rad: float = 0.0,
    rail_mm: float = 0.0,
    rail_stroke_mm: float | None = None,
    rail_axis: Sequence[float] = (1.0, 0.0, 0.0),
    geometry: ArmGeometry | None = None,
    legacy_j2_limit: bool = False,
) -> FKResult:
    """Compute exact 3D TCP, wrist, elbow, and plate poses from ``(lift_m, j2_rad, j3_rad, j4_rad)``."""
    spec = resolve_variant(variant)
    rmm = _validate_rail_mm(rail_mm, rail_stroke_mm)
    if len(joints) != 4:
        raise ValueError("joints must contain 4 values: (lift_m, j2_rad, j3_rad, j4_rad)")
    lift_m, j2_rad, j3_rad, j4_rad = (_req_finite(v, "joint") for v in joints)
    geom = geometry if geometry is not None else geometry_for_variant(spec, legacy_j2_limit=legacy_j2_limit)
    eff_bx, eff_by, eff_bz = effective_base_m(base_m, rmm, rail_axis)
    tcp_y = eff_by + geom.rest_tcp_height_m + lift_m
    shoulder_world = base_yaw_rad + j2_rad
    elbow = (
        eff_bx + geom.upper_m * cos(shoulder_world),
        tcp_y,
        eff_bz - geom.upper_m * sin(shoulder_world),
    )
    forearm_world = shoulder_world + j3_rad
    wrist = (
        elbow[0] + geom.forearm_m * cos(forearm_world),
        tcp_y,
        elbow[2] - geom.forearm_m * sin(forearm_world),
    )
    tool_heading = forearm_world + j4_rad
    tcp = (
        wrist[0] + geom.tool_m * cos(tool_heading),
        tcp_y,
        wrist[2] - geom.tool_m * sin(tool_heading),
    )
    geom_heading = replace(geom, tool_heading_rad=tool_heading)
    plate = geom_heading.plate_from_tcp(tcp)
    return FKResult(
        tcp_m=tcp,
        plate_m=plate,
        wrist_m=wrist,
        elbow_m=elbow,
        effective_base_m=(eff_bx, eff_by, eff_bz),
        gripper_yaw_deg=degrees(tool_heading),
        joints=(lift_m, j2_rad, j3_rad, j4_rad),
        rail_mm=rmm,
    )


def inverse_kinematics(
    target_tcp_m: Sequence[float],
    *,
    gripper_yaw_deg: float = 0.0,
    elbow_sign: int = 1,
    variant: str | ArmVariantSpec = "pf400_z400",
    base_m: Sequence[float] = (0.0, 0.0, 0.0),
    base_yaw_rad: float = 0.0,
    rail_mm: float = 0.0,
    rail_stroke_mm: float | None = None,
    rail_axis: Sequence[float] = (1.0, 0.0, 0.0),
    previous_joints: Sequence[float] | None = None,
    geometry: ArmGeometry | None = None,
    legacy_j2_limit: bool = False,
) -> tuple[float, float, float, float]:
    """Solve ``(lift_m, j2_rad, j3_rad, j4_rad)`` for a 3D TCP target and ``gripper_yaw_deg``."""
    if type(elbow_sign) is not int or elbow_sign not in (-1, 1):
        raise ValueError("elbow_sign must be -1 or 1")
    spec = resolve_variant(variant)
    rmm = _validate_rail_mm(rail_mm, rail_stroke_mm)
    if len(target_tcp_m) != 3:
        raise ValueError("target_tcp_m must be a 3-sequence (x, y, z) in meters")
    tx, ty, tz = (_req_finite(v, "target_tcp_m") for v in target_tcp_m)
    yaw_deg = _req_finite(gripper_yaw_deg, "gripper_yaw_deg")
    tool_heading = radians(yaw_deg)

    geom = geometry if geometry is not None else geometry_for_variant(spec, legacy_j2_limit=legacy_j2_limit)
    eff_bx, eff_by, eff_bz = effective_base_m(base_m, rmm, rail_axis)

    lift_m = ty - eff_by - geom.rest_tcp_height_m
    min_lift, max_lift = geom.lift_window_m
    if not min_lift - EPS <= lift_m <= max_lift + EPS:
        raise MotionBlocked(
            f"J1 vertical reach exceeded for {spec.asset_id}: lift_mm={lift_m * 1000.0:.2f} "
            f"outside [{min_lift * 1000.0:.1f}, {max_lift * 1000.0:.1f}]"
        )
    lift_m = min(max_lift, max(min_lift, lift_m))

    wx = tx - geom.tool_m * cos(tool_heading)
    wz = tz + geom.tool_m * sin(tool_heading)
    dx = wx - eff_bx
    dy_plane = eff_bz - wz
    radius = hypot(dx, dy_plane)
    min_r, max_r = geom.reach_window_m
    if not min_r - EPS <= radius <= max_r + EPS:
        raise MotionBlocked(
            f"Horizontal reach exceeded for {spec.asset_id}: wrist_radius_mm={radius * 1000.0:.2f} "
            f"outside [{min_r * 1000.0:.1f}, {max_r * 1000.0:.1f}]"
        )

    upper, forearm = geom.upper_m, geom.forearm_m
    cos_j3 = (radius**2 - (upper**2 + forearm**2)) / (2.0 * upper * forearm)
    j3_rad = elbow_sign * acos(min(1.0, max(-1.0, cos_j3)))
    j2_raw = atan2(dy_plane, dx) - atan2(forearm * sin(j3_rad), upper + forearm * cos(j3_rad)) - base_yaw_rad
    prev_j2 = float(previous_joints[1]) if previous_joints is not None else 0.0
    j2_rad = angle_near(j2_raw, prev_j2)
    j4_raw = tool_heading - base_yaw_rad - j2_rad - j3_rad
    prev_j4 = float(previous_joints[3]) if previous_joints is not None else 0.0
    j4_rad = angle_near(j4_raw, prev_j4)

    if abs(angle_near(j2_rad, 0.0)) > geom.j2_limit_rad + EPS:
        raise MotionBlocked(
            f"J2 shoulder limit exceeded: {degrees(j2_rad):.2f} deg outside +/-{degrees(geom.j2_limit_rad):.1f} deg"
        )
    if geom.j3_limit_rad is not None and abs(j3_rad) > geom.j3_limit_rad + EPS:
        raise MotionBlocked(
            f"J3 elbow limit exceeded: {degrees(j3_rad):.2f} deg outside +/-{degrees(geom.j3_limit_rad):.1f} deg"
        )
    j4_lim = radians(spec.j4_limit_deg)
    if abs(j4_rad) > j4_lim + EPS:
        raise MotionBlocked(
            f"J4 wrist limit exceeded: {degrees(j4_rad):.2f} deg outside +/-{spec.j4_limit_deg:.1f} deg"
        )
    return (lift_m, j2_rad, j3_rad, j4_rad)


# ---------------------------------------------------------------------------
# 4. Dynamic Instrument Door/Lid/Hood/Tray Obstacles
# ---------------------------------------------------------------------------

VALID_DOOR_FLAGS: frozenset[str] = frozenset(("lid_open", "hood_open", "tray_open", "door_open"))


@dataclass(frozen=True)
class DoorObstacleSpec:
    device_id: str
    flag: str  # lid_open | hood_open | tray_open | door_open
    part_name: str
    closed_box: Box
    open_box: Box | None = None

    def __post_init__(self) -> None:
        if self.flag not in VALID_DOOR_FLAGS:
            raise ValueError(f"Unsupported door flag {self.flag!r}; expected one of {sorted(VALID_DOOR_FLAGS)}")


def build_door_obstacles(
    device_states: Mapping[str, Mapping[str, Any]],
    door_specs: Sequence[DoorObstacleSpec],
) -> tuple[Box, ...]:
    """Build dynamic ``extra_obstacles`` from live instrument door/lid/hood/tray flags.

    Closed doors emit their ``closed_box`` named with ``part_name`` so ``MotionBlocked`` names the
    exact obstructing part (for example ``centrifuge.lid`` or ``incubator.door``).
    """
    obstacles: list[Box] = []
    for spec in door_specs:
        state = device_states.get(spec.device_id, {})
        is_open = bool(state.get(spec.flag, False)) if isinstance(state, Mapping) else False
        if not is_open:
            box = spec.closed_box
            if box.name != spec.part_name:
                box = Box(spec.part_name, box.lower, box.upper)
            obstacles.append(box)
        elif spec.open_box is not None:
            obstacles.append(spec.open_box)
    return tuple(obstacles)


# ---------------------------------------------------------------------------
# 5. Grasp / Place Validation & Open-Plate Transit Splash Physics
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PickValidationResult:
    ok: bool
    error_code: str | None
    message: str
    measured_width_mm: float
    mass_g: float
    profile: LabwareProfile | None = None


@dataclass(frozen=True)
class PlaceValidationResult:
    ok: bool
    error_code: str | None
    message: str


@dataclass(frozen=True)
class TransitSplashResult:
    affected: bool
    spilled_ul: float
    per_well_spilled_ul: dict[str, float]
    cross_contamination_wells: tuple[str, ...]
    cross_contamination_risk: bool


def validate_pick(
    labware_type: str | LabwareProfile,
    *,
    grip_width_mm: float,
    grip_force_n: float,
    grip_height_mm: float,
    grip_side: str = "short",
    mass_g: float | None = None,
    object_present: bool = True,
    max_payload_g: float | None = None,
) -> PickValidationResult:
    """Validate a pick attempt against payload, force (slip/crush), width, height, and encoder checks."""
    profile = resolve_labware_profile(labware_type)
    width_mm = _req_finite(grip_width_mm, "grip_width_mm")
    force_n = _req_finite(grip_force_n, "grip_force_n")
    height_mm = _req_finite(grip_height_mm, "grip_height_mm")
    total_mass_g = profile.empty_mass_g if mass_g is None else _req_finite(mass_g, "mass_g", minimum=0.0)
    payload_cap = _param("pf400.max_payload_g") if max_payload_g is None else float(max_payload_g)

    min_close_n, max_close_n = _param("pf400.grip_close_force_range_n")
    if force_n < min_close_n - EPS or force_n > max_close_n + EPS:
        return PickValidationResult(
            ok=False,
            error_code="force_out_of_range",
            message=f"grip_force_n={force_n} outside servo gripper closing range [{min_close_n}, {max_close_n}] N",
            measured_width_mm=width_mm,
            mass_g=total_mass_g,
            profile=profile,
        )

    if total_mass_g > payload_cap + EPS:
        return PickValidationResult(
            ok=False,
            error_code="payload_exceeded",
            message=f"Total payload {total_mass_g:.1f} g exceeds PF400 limit {payload_cap:.1f} g",
            measured_width_mm=width_mm,
            mass_g=total_mass_g,
            profile=profile,
        )

    target_w = profile.target_grip_width_mm(grip_side)
    if not object_present:
        measured = max(_param("pf400.jaw_min_width_mm"), width_mm)
        return PickValidationResult(
            ok=False,
            error_code="empty_grasp",
            message=(
                f"Gripper encoder read measured_width_mm={measured:.2f} mm with no carrier resistance "
                f"(expected {target_w:.2f} +/- {profile.grip_width_tolerance_mm:.2f} mm)"
            ),
            measured_width_mm=measured,
            mass_g=0.0,
            profile=profile,
        )

    if abs(width_mm - target_w) > profile.grip_width_tolerance_mm + EPS:
        return PickValidationResult(
            ok=False,
            error_code="width_mismatch",
            message=(
                f"grip_width_mm={width_mm:.2f} outside {profile.name} {grip_side}-side window "
                f"{target_w:.2f} +/- {profile.grip_width_tolerance_mm:.2f} mm"
            ),
            measured_width_mm=width_mm,
            mass_g=total_mass_g,
            profile=profile,
        )

    h_lo, h_hi = profile.valid_grip_height_range_mm
    if not h_lo - EPS <= height_mm <= h_hi + EPS:
        return PickValidationResult(
            ok=False,
            error_code="grip_height_invalid",
            message=f"grip_height_mm={height_mm:.2f} outside valid {profile.name} band [{h_lo:.1f}, {h_hi:.1f}] mm",
            measured_width_mm=target_w,
            mass_g=total_mass_g,
            profile=profile,
        )

    if force_n < profile.min_safe_force_n - EPS:
        return PickValidationResult(
            ok=False,
            error_code="slip_drop",
            message=(
                f"grip_force_n={force_n:.2f} N below {profile.name} minimum safe force "
                f"{profile.min_safe_force_n:.2f} N (slip_drop)"
            ),
            measured_width_mm=target_w,
            mass_g=total_mass_g,
            profile=profile,
        )

    if force_n > profile.max_safe_force_n + EPS:
        return PickValidationResult(
            ok=False,
            error_code="crush_fault",
            message=(
                f"grip_force_n={force_n:.2f} N exceeds {profile.name} maximum safe force "
                f"{profile.max_safe_force_n:.2f} N (crush_fault)"
            ),
            measured_width_mm=max(_param("pf400.jaw_min_width_mm"), target_w - 2.0),
            mass_g=total_mass_g,
            profile=profile,
        )

    return PickValidationResult(
        ok=True,
        error_code=None,
        message="ok",
        measured_width_mm=target_w,
        mass_g=total_mass_g,
        profile=profile,
    )


def _angular_diff_deg(a_deg: float, b_deg: float) -> float:
    diff = (a_deg - b_deg + 180.0) % 360.0 - 180.0
    return abs(diff)


def validate_place(
    *,
    labware_type: str | LabwareProfile,
    release_width_mm: float,
    grip_side: str = "short",
    expected_a1_deg: float | None = None,
    actual_a1_deg: float = 0.0,
    a1_tolerance_deg: float = 5.0,
    approach: str = "vertical",
    allowed_approaches: Sequence[str] = ("vertical", "along", "across"),
    slot_max_open_width_mm: float | None = None,
) -> PlaceValidationResult:
    """Validate placement orientation (A1), approach axis, and release jaw clearance."""
    profile = resolve_labware_profile(labware_type)
    rel_w = _req_finite(release_width_mm, "release_width_mm")
    if approach not in ("vertical", "along", "across"):
        return PlaceValidationResult(
            ok=False,
            error_code="invalid_approach_axis",
            message=f"Unknown approach axis {approach!r}",
        )
    if approach not in allowed_approaches:
        return PlaceValidationResult(
            ok=False,
            error_code="invalid_approach_axis",
            message=f"Approach {approach!r} not permitted for target slot (allowed: {tuple(allowed_approaches)})",
        )
    if expected_a1_deg is not None:
        err = _angular_diff_deg(actual_a1_deg, expected_a1_deg)
        if err > a1_tolerance_deg + EPS:
            return PlaceValidationResult(
                ok=False,
                error_code="a1_orientation_mismatch",
                message=(
                    f"A1 orientation {actual_a1_deg % 360.0:.1f} deg does not match required "
                    f"{expected_a1_deg % 360.0:.1f} deg (error {err:.1f} deg)"
                ),
            )
    body_w = profile.target_grip_width_mm(grip_side)
    min_release = body_w + _param("pf400.tray_side_clearance_mm")
    if rel_w < min_release - EPS:
        return PlaceValidationResult(
            ok=False,
            error_code="insufficient_release_width",
            message=f"release_width_mm={rel_w:.2f} too narrow to release {profile.name} (need >= {min_release:.2f} mm)",
        )
    if slot_max_open_width_mm is not None and rel_w > float(slot_max_open_width_mm) + EPS:
        return PlaceValidationResult(
            ok=False,
            error_code="tray_side_clearance_violation",
            message=(
                f"release_width_mm={rel_w:.2f} exceeds slot lateral clearance limit "
                f"{float(slot_max_open_width_mm):.2f} mm"
            ),
        )
    return PlaceValidationResult(ok=True, error_code=None, message="ok")


def compute_transit_splash(
    plate: Any,
    *,
    speed_pct: float,
    accel_g: float,
    distance_m: float,
) -> TransitSplashResult:
    """Apply deterministic transit splash to an open, unlidded, unsealed liquid plate moved too fast.

    Sealed plates (``seal != 'none'``), lidded plates (``plate.lidded == True``), and moves within
    safe speed and acceleration limits experience zero splash. When triggered, liquid and dissolved
    dye leave each well proportionally so remaining concentration stays physically consistent, and
    affected wells plus orthogonal neighbors are flagged for cross-contamination risk.
    """
    speed = _req_finite(speed_pct, "speed_pct", minimum=1.0, maximum=100.0)
    accel = _req_finite(accel_g, "accel_g", minimum=0.05, maximum=_param("pf400.max_accel_g"))
    dist_m = _req_finite(distance_m, "distance_m", minimum=0.0)

    if plate is None or dist_m <= EPS:
        return TransitSplashResult(False, 0.0, {}, (), False)
    if getattr(plate, "seal", "none") != "none" or bool(getattr(plate, "lidded", False)):
        return TransitSplashResult(False, 0.0, {}, (), False)

    safe_speed = _param("pf400.transit_safe_speed_pct")
    safe_accel = _param("pf400.transit_safe_accel_g")
    max_accel = _param("pf400.max_accel_g")
    speed_excess = max(0.0, (speed - safe_speed) / max(1.0, 100.0 - safe_speed))
    accel_excess = max(0.0, (accel - safe_accel) / max(EPS, max_accel - safe_accel))
    severity = min(1.0, max(speed_excess, accel_excess) * min(1.0, dist_m / 0.25))
    if severity <= EPS:
        return TransitSplashResult(False, 0.0, {}, (), False)

    max_frac = _param("pf400.transit_splash_max_fraction")
    per_well: dict[str, float] = {}
    contaminated: set[str] = set()
    total_spilled = 0.0
    cap_ul = float(getattr(plate, "well_capacity_ul", 200.0))

    for name in sorted(plate.wells):
        well = plate.wells[name]
        column_ul = float(well.volume_ul) - float(getattr(well, "droplet_ul", 0.0))
        if column_ul <= EPS:
            continue
        fill = min(1.0, max(0.05, column_ul / max(1.0, cap_ul)))
        frac = min(max_frac, max_frac * severity * (0.35 + 0.65 * fill))
        spilled = round(min(column_ul, column_ul * frac), 6)
        if spilled <= 0.0:
            continue
        keep_ratio = max(0.0, (well.volume_ul - spilled) / well.volume_ul)
        plate.wells[name] = replace(
            well,
            volume_ul=well.volume_ul - spilled,
            dye_nmol=well.dye_nmol * keep_ratio,
        )
        per_well[name] = spilled
        total_spilled += spilled
        contaminated.add(name)
        try:
            for nb in plate_devices._neighbours(name):
                contaminated.add(nb)
        except (ValueError, TypeError):
            pass

    if total_spilled <= 0.0:
        return TransitSplashResult(False, 0.0, {}, (), False)
    return TransitSplashResult(
        affected=True,
        spilled_ul=round(total_spilled, 6),
        per_well_spilled_ul=per_well,
        cross_contamination_wells=tuple(sorted(contaminated)),
        cross_contamination_risk=True,
    )


# ---------------------------------------------------------------------------
# 6. Stateful Fine-Manipulation Controller + Frozen Replay Frame Export
# ---------------------------------------------------------------------------


class PF400FineController:
    """Stateful fine-manipulation motion kernel for any of the 6 PF400 arm variants with optional linear rail.

    Reuses ``PreciseFlexMotion.check`` for upper-arm, forearm, gripper, held-labware, column,
    base-plate, and dynamic door-obstacle collision checking, while exporting the frozen
    ``fine_ops`` replay trajectory schema shared with ``labdojo/panel/pf400_fine_replay.js``.
    """

    def __init__(
        self,
        variant: str | ArmVariantSpec = "pf400_z400",
        *,
        base_m: Sequence[float] = (0.0, 0.0, 0.0),
        base_yaw_rad: float = 0.0,
        elbow_sign: int = 1,
        rail_stroke_mm: float | None = None,
        rail_axis: Sequence[float] = (1.0, 0.0, 0.0),
        initial_joints: Sequence[float] | None = None,
        initial_rail_mm: float = 0.0,
        initial_gripper_width_mm: float | None = None,
        obstacles: Sequence[Box] = (),
        legacy_j2_limit: bool = False,
        pose_collision_hook: Callable[[FKResult, tuple[float, float, float, float], float, Sequence[Box]], None] | None = None,
    ) -> None:
        if type(elbow_sign) is not int or elbow_sign not in (-1, 1):
            raise ValueError("elbow_sign must be -1 or 1")
        self.variant = resolve_variant(variant)
        self.legacy_j2_limit = bool(legacy_j2_limit)
        self.base_m = tuple(_req_finite(v, "base_m") for v in base_m)
        if len(self.base_m) != 3:
            raise ValueError("base_m must be a 3-sequence (x, y, z)")
        self.base_yaw_rad = _req_finite(base_yaw_rad, "base_yaw_rad")
        self.elbow_sign = elbow_sign
        self.rail_axis = _normalize_rail_axis(rail_axis)
        self.rail_spec: LinearRailSpec | None = resolve_rail_spec(rail_stroke_mm)
        self.rail_stroke_mm: float | None = None if self.rail_spec is None else self.rail_spec.stroke_mm
        self.rail_mm = _validate_rail_mm(initial_rail_mm, self.rail_stroke_mm)
        self.base_geometry = geometry_for_variant(self.variant, legacy_j2_limit=self.legacy_j2_limit)
        self.obstacles: tuple[Box, ...] = tuple(obstacles)
        self.pose_collision_hook = pose_collision_hook

        if initial_joints is None:
            self.joints: tuple[float, float, float, float] = (0.12, 0.0, radians(60.0) * elbow_sign, radians(-60.0) * elbow_sign)
        else:
            if len(initial_joints) != 4:
                raise ValueError("initial_joints must be a 4-sequence (lift_m, j2_rad, j3_rad, j4_rad)")
            self.joints = tuple(_req_finite(v, "initial_joints") for v in initial_joints)  # type: ignore[assignment]

        default_open_mm = (
            self.base_geometry.jaw_open_gap_m * 1000.0
            if self.base_geometry.jaw_open_gap_m is not None
            else 119.46
        )
        self.gripper_width_mm = default_open_mm if initial_gripper_width_mm is None else _req_finite(
            initial_gripper_width_mm,
            "initial_gripper_width_mm",
            minimum=_param("pf400.jaw_min_width_mm"),
            maximum=_param("pf400.jaw_max_width_mm"),
        )
        self.measured_width_mm = self.gripper_width_mm
        self.grip_force_n = _param("pf400.grip_open_force_range_n")[0]
        self.holding: str | None = None
        self.held_labware: str | None = None
        self.held_grip_side: str = "short"
        self.held_mass_g: float = 0.0
        self.a1_orientation_deg: float = 0.0
        self.lid_state: str = "none"
        self.time_s: float = 0.0
        self._frames: list[dict[str, Any]] = []
        self._check_pose(self.joints, rail_mm=self.rail_mm, extra_obstacles=())
        self._record_frame()

    @property
    def current_fk(self) -> FKResult:
        return forward_kinematics(
            self.joints,
            variant=self.variant,
            base_m=self.base_m,
            base_yaw_rad=self.base_yaw_rad,
            rail_mm=self.rail_mm,
            rail_stroke_mm=self.rail_stroke_mm,
            rail_axis=self.rail_axis,
            geometry=self.active_geometry(),
            legacy_j2_limit=self.legacy_j2_limit,
        )

    def active_geometry(self, *, tool_heading_rad: float | None = None) -> ArmGeometry:
        labware_prof = LABWARE_PROFILES[self.held_labware] if self.held_labware in LABWARE_PROFILES else None
        heading = (
            tool_heading_rad
            if tool_heading_rad is not None
            else (self.base_yaw_rad + self.joints[1] + self.joints[2] + self.joints[3])
        )
        return geometry_for_variant(
            self.variant,
            legacy_j2_limit=self.legacy_j2_limit,
            labware=labware_prof,
            grip_side=self.held_grip_side,
            gripper_yaw_deg=degrees(heading),
            plate_yaw_deg=self.a1_orientation_deg,
        )

    def _grip_ratio(self, geom: ArmGeometry) -> float:
        if geom.jaw_closed_gap_m is None or geom.jaw_open_gap_m is None:
            return 1.0 if self.holding is not None else 0.0
        gap_m = self.gripper_width_mm / 1000.0
        span = geom.jaw_open_gap_m - geom.jaw_closed_gap_m
        if span <= EPS:
            return 0.0
        return min(1.0, max(0.0, (geom.jaw_open_gap_m - gap_m) / span))

    def _check_pose(
        self,
        joints: tuple[float, float, float, float],
        *,
        rail_mm: float,
        extra_obstacles: Sequence[Box],
    ) -> FKResult:
        lift_m, j2_rad, j3_rad, j4_rad = joints
        min_lift, max_lift = self.base_geometry.lift_window_m
        if not min_lift - EPS <= lift_m <= max_lift + EPS:
            raise MotionBlocked(
                f"J1 lift {lift_m * 1000.0:.2f} mm outside [{min_lift * 1000.0:.1f}, {max_lift * 1000.0:.1f}] mm"
            )
        if abs(angle_near(j2_rad, 0.0)) > self.base_geometry.j2_limit_rad + EPS:
            raise MotionBlocked("upper arm collision with arm.column (J2 limit)")
        if self.base_geometry.j3_limit_rad is not None and abs(j3_rad) > self.base_geometry.j3_limit_rad + EPS:
            raise MotionBlocked("J3 joint limit")
        if abs(j4_rad) > radians(self.variant.j4_limit_deg) + EPS:
            raise MotionBlocked("J4 joint limit")

        tool_heading = self.base_yaw_rad + j2_rad + j3_rad + j4_rad
        geom = self.active_geometry(tool_heading_rad=tool_heading)
        fk = forward_kinematics(
            joints,
            variant=self.variant,
            base_m=self.base_m,
            base_yaw_rad=self.base_yaw_rad,
            rail_mm=rail_mm,
            rail_stroke_mm=self.rail_stroke_mm,
            rail_axis=self.rail_axis,
            geometry=geom,
            legacy_j2_limit=self.legacy_j2_limit,
        )

        # Reuse PreciseFlexMotion's exact link/gripper/plate/column/base_plate collision checks.
        checker = object.__new__(PreciseFlexMotion)
        checker.geometry = geom
        checker.base = fk.effective_base_m
        checker.yaw = self.base_yaw_rad
        checker.yaw_cos = cos(self.base_yaw_rad)
        checker.yaw_sin = sin(self.base_yaw_rad)
        checker.elbow_sign = self.elbow_sign
        checker.obstacles = self.obstacles
        checker.column = geom.column.padded(geom.column_clearance_m)

        carrying = self.holding is not None
        checker.check(
            fk.plate_m,
            joints,
            carrying=carrying,
            grip=self._grip_ratio(geom),
            extra_obstacles=tuple(extra_obstacles),
        )
        # Also verify carrying_tool_box explicitly against all obstacles when holding non-standard labware.
        if carrying and geom.carrying_tool_box is not None and geom.jaw_box is not None:
            yaw = geom.tool_heading_rad - pi / 2.0
            c, s = cos(yaw), sin(yaw)
            tx, ty, tz = fk.tcp_m
            lo, hi = geom.carrying_tool_box.lower, geom.carrying_tool_box.upper
            pts = [
                (tx + u * c + v * s, tz - u * s + v * c)
                for u in (lo[0], hi[0])
                for v in (lo[2], hi[2])
            ]
            c_lower = (min(p[0] for p in pts), ty + lo[1], min(p[1] for p in pts))
            c_upper = (max(p[0] for p in pts), ty + hi[1], max(p[1] for p in pts))
            for box in (*self.obstacles, *extra_obstacles):
                if box.intersects(c_lower, c_upper):
                    raise MotionBlocked(f"held labware collision with {box.name}")
        if self.pose_collision_hook is not None:
            self.pose_collision_hook(fk, joints, rail_mm, extra_obstacles)
        return fk

    def _record_frame(self) -> None:
        self._frames.append(
            {
                "t": round(self.time_s, 6),
                "joints": [round(v, 6) for v in self.joints],
                "gripper_width_mm": round(self.gripper_width_mm, 3),
                "grip_force_n": round(self.grip_force_n, 3),
                "rail_mm": round(self.rail_mm, 3),
                "holding": self.holding,
                "held_labware": self.held_labware,
                "a1_orientation_deg": round(self.a1_orientation_deg % 360.0, 3),
                "lid_state": self.lid_state,
            }
        )

    def _travel_duration_s(
        self,
        tcp_dist_m: float,
        rail_delta_mm: float,
        j4_delta_rad: float,
        *,
        speed_pct: float,
        accel_g: float,
    ) -> float:
        speed = _req_finite(speed_pct, "speed_pct", minimum=1.0, maximum=100.0)
        accel = _req_finite(accel_g, "accel_g", minimum=0.05, maximum=_param("pf400.max_accel_g"))
        tcp_speed_m_s = (_param("pf400.max_tcp_speed_mm_s") / 1000.0) * (speed / 100.0)
        accel_m_s2 = accel * 9.80665
        t_arm = 0.0
        if tcp_dist_m > EPS:
            t_arm = (tcp_dist_m / max(EPS, tcp_speed_m_s)) + (tcp_speed_m_s / max(EPS, accel_m_s2)) * 0.25
        t_rail = 0.0
        if abs(rail_delta_mm) > EPS and self.rail_spec is not None:
            rail_speed = self.rail_spec.max_speed_mm_s * (speed / 100.0)
            t_rail = abs(rail_delta_mm) / max(EPS, rail_speed)
        t_rot = abs(j4_delta_rad) / max(EPS, radians(360.0) * (speed / 100.0))
        return max(0.05, t_arm, t_rail, t_rot)

    def move_joints(
        self,
        *,
        lift_mm: float | None = None,
        j2_deg: float | None = None,
        j3_deg: float | None = None,
        j4_deg: float | None = None,
        rail_mm: float | None = None,
        speed_pct: float = 50.0,
        accel_g: float = 0.5,
        extra_obstacles: Sequence[Box] = (),
        held_plate: Any = None,
    ) -> dict[str, Any]:
        """Move directly in joint space with step-by-step collision verification."""
        target_rail = self.rail_mm if rail_mm is None else _validate_rail_mm(rail_mm, self.rail_stroke_mm)
        target_joints = (
            self.joints[0] if lift_mm is None else _req_finite(lift_mm, "lift_mm") / 1000.0,
            self.joints[1] if j2_deg is None else radians(_req_finite(j2_deg, "j2_deg")),
            self.joints[2] if j3_deg is None else radians(_req_finite(j3_deg, "j3_deg")),
            self.joints[3] if j4_deg is None else radians(_req_finite(j4_deg, "j4_deg")),
        )
        start_fk = self.current_fk
        end_fk = self._check_pose(target_joints, rail_mm=target_rail, extra_obstacles=extra_obstacles)

        max_ang = max(abs(b - a) for a, b in zip(self.joints[1:], target_joints[1:]))
        tcp_dist = dist(start_fk.tcp_m, end_fk.tcp_m)
        steps = max(1, ceil(max(tcp_dist / SAMPLE_SPACING_M, max_ang / radians(5.0), abs(target_rail - self.rail_mm) / 20.0)))
        dur = self._travel_duration_s(
            tcp_dist,
            target_rail - self.rail_mm,
            target_joints[3] - self.joints[3],
            speed_pct=speed_pct,
            accel_g=accel_g,
        )

        # Pre-check full interpolated path before committing state mutation (atomic failure).
        sampled: list[tuple[float, tuple[float, float, float, float], float]] = []
        for idx in range(1, steps + 1):
            frac = idx / steps
            j_step = tuple(a + frac * (b - a) for a, b in zip(self.joints, target_joints))
            r_step = self.rail_mm + frac * (target_rail - self.rail_mm)
            self._check_pose(j_step, rail_mm=r_step, extra_obstacles=extra_obstacles)  # type: ignore[arg-type]
            sampled.append((self.time_s + dur * frac, j_step, r_step))  # type: ignore[arg-type]

        delta_yaw_deg = end_fk.gripper_yaw_deg - start_fk.gripper_yaw_deg
        for t_step, j_step, r_step in sampled:
            self.time_s = t_step
            self.joints = j_step
            self.rail_mm = r_step
            self._record_frame()
        if self.holding is not None:
            self.a1_orientation_deg = (self.a1_orientation_deg + delta_yaw_deg) % 360.0
            self._frames[-1]["a1_orientation_deg"] = round(self.a1_orientation_deg, 3)

        splash = compute_transit_splash(held_plate, speed_pct=speed_pct, accel_g=accel_g, distance_m=tcp_dist)
        return {
            "motion_mode": "joint",
            "duration_s": round(dur, 4),
            "distance_m": round(tcp_dist, 6),
            "tcp_m": [round(v, 6) for v in end_fk.tcp_m],
            "joints": [round(v, 6) for v in self.joints],
            "rail_mm": round(self.rail_mm, 3),
            "gripper_yaw_deg": round(end_fk.gripper_yaw_deg, 3),
            "spilled_ul": splash.spilled_ul,
            "cross_contamination_risk": splash.cross_contamination_risk,
            "cross_contamination_wells": list(splash.cross_contamination_wells),
        }

    def move_to(
        self,
        target_tcp_m: Sequence[float],
        *,
        gripper_yaw_deg: float | None = None,
        elbow_sign: int | None = None,
        rail_mm: float | None = None,
        approach: str = "vertical",
        approach_mm: float = 0.0,
        motion_mode: str = "linear",
        speed_pct: float = 50.0,
        accel_g: float = 0.5,
        extra_obstacles: Sequence[Box] = (),
        held_plate: Any = None,
    ) -> dict[str, Any]:
        """Move TCP to a 3D target with optional approach vector and linear/joint interpolation."""
        if motion_mode not in ("linear", "joint"):
            raise ValueError(f"motion_mode must be 'linear' or 'joint', got {motion_mode!r}")
        if approach not in ("vertical", "along", "across"):
            raise ValueError(f"approach must be 'vertical', 'along', or 'across', got {approach!r}")
        app_m = _req_finite(approach_mm, "approach_mm", minimum=0.0) / 1000.0
        tx, ty, tz = (_req_finite(v, "target_tcp_m") for v in target_tcp_m)
        use_elbow = self.elbow_sign if elbow_sign is None else elbow_sign
        if type(use_elbow) is not int or use_elbow not in (-1, 1):
            raise ValueError("elbow_sign must be -1 or 1")
        target_rail = self.rail_mm if rail_mm is None else _validate_rail_mm(rail_mm, self.rail_stroke_mm)
        start_fk = self.current_fk
        target_yaw = start_fk.gripper_yaw_deg if gripper_yaw_deg is None else _req_finite(gripper_yaw_deg, "gripper_yaw_deg")
        heading_rad = radians(target_yaw)

        waypoints: list[tuple[float, float, float]] = []
        if app_m > EPS:
            if approach == "vertical":
                waypoints.append((tx, ty + app_m, tz))
            elif approach == "along":
                waypoints.append((tx - app_m * cos(heading_rad), ty, tz + app_m * sin(heading_rad)))
            else:
                waypoints.append((tx + app_m * sin(heading_rad), ty, tz + app_m * cos(heading_rad)))
        waypoints.append((tx, ty, tz))

        # Plan and collision-check every segment atomically before committing state changes.
        planned: list[tuple[float, tuple[float, float, float, float], float]] = []
        cur_tcp = start_fk.tcp_m
        cur_joints = self.joints
        cur_rail = self.rail_mm
        cur_yaw = start_fk.gripper_yaw_deg
        cur_t = self.time_s
        total_dist = 0.0
        total_dur = 0.0

        for seg_idx, wp in enumerate(waypoints):
            seg_rail = target_rail if seg_idx == 0 else target_rail
            seg_yaw = target_yaw
            end_joints = inverse_kinematics(
                wp,
                gripper_yaw_deg=seg_yaw,
                elbow_sign=use_elbow,
                variant=self.variant,
                base_m=self.base_m,
                base_yaw_rad=self.base_yaw_rad,
                rail_mm=seg_rail,
                rail_stroke_mm=self.rail_stroke_mm,
                rail_axis=self.rail_axis,
                previous_joints=cur_joints,
                geometry=self.active_geometry(tool_heading_rad=radians(seg_yaw)),
                legacy_j2_limit=self.legacy_j2_limit,
            )
            seg_dist = dist(cur_tcp, wp)
            steps = max(1, ceil(max(seg_dist / SAMPLE_SPACING_M, abs(seg_rail - cur_rail) / 20.0, abs(seg_yaw - cur_yaw) / 5.0)))
            seg_dur = self._travel_duration_s(
                seg_dist,
                seg_rail - cur_rail,
                end_joints[3] - cur_joints[3],
                speed_pct=speed_pct,
                accel_g=accel_g,
            )
            prev_j = cur_joints
            for idx in range(1, steps + 1):
                frac = idx / steps
                r_step = cur_rail + frac * (seg_rail - cur_rail)
                if motion_mode == "linear":
                    p_step = tuple(a + frac * (b - a) for a, b in zip(cur_tcp, wp))
                    y_step = cur_yaw + frac * (seg_yaw - cur_yaw)
                    j_step = inverse_kinematics(
                        p_step,
                        gripper_yaw_deg=y_step,
                        elbow_sign=use_elbow,
                        variant=self.variant,
                        base_m=self.base_m,
                        base_yaw_rad=self.base_yaw_rad,
                        rail_mm=r_step,
                        rail_stroke_mm=self.rail_stroke_mm,
                        rail_axis=self.rail_axis,
                        previous_joints=prev_j,
                        geometry=self.active_geometry(tool_heading_rad=radians(y_step)),
                        legacy_j2_limit=self.legacy_j2_limit,
                    )
                else:
                    j_step = tuple(a + frac * (b - a) for a, b in zip(cur_joints, end_joints))  # type: ignore[assignment]
                self._check_pose(j_step, rail_mm=r_step, extra_obstacles=extra_obstacles)
                prev_j = j_step
                planned.append((cur_t + seg_dur * frac, j_step, r_step))
            cur_tcp = wp
            cur_joints = end_joints
            cur_rail = seg_rail
            cur_yaw = seg_yaw
            cur_t += seg_dur
            total_dist += seg_dist
            total_dur += seg_dur

        self.elbow_sign = use_elbow
        delta_yaw_deg = target_yaw - start_fk.gripper_yaw_deg
        for t_step, j_step, r_step in planned:
            self.time_s = t_step
            self.joints = j_step
            self.rail_mm = r_step
            self._record_frame()
        if self.holding is not None:
            self.a1_orientation_deg = (self.a1_orientation_deg + delta_yaw_deg) % 360.0
            self._frames[-1]["a1_orientation_deg"] = round(self.a1_orientation_deg, 3)

        splash = compute_transit_splash(held_plate, speed_pct=speed_pct, accel_g=accel_g, distance_m=total_dist)
        return {
            "motion_mode": motion_mode,
            "approach": approach,
            "approach_mm": round(app_m * 1000.0, 3),
            "duration_s": round(total_dur, 4),
            "distance_m": round(total_dist, 6),
            "tcp_m": [round(v, 6) for v in cur_tcp],
            "joints": [round(v, 6) for v in self.joints],
            "rail_mm": round(self.rail_mm, 3),
            "gripper_yaw_deg": round(target_yaw, 3),
            "spilled_ul": splash.spilled_ul,
            "cross_contamination_risk": splash.cross_contamination_risk,
            "cross_contamination_wells": list(splash.cross_contamination_wells),
        }

    def set_gripper(
        self,
        width_mm: float,
        *,
        force_n: float | None = None,
        object_width_mm: float | None = None,
        slot_max_open_width_mm: float | None = None,
        extra_obstacles: Sequence[Box] = (),
    ) -> dict[str, Any]:
        """Actuate servo gripper fingers with force bounds, tray clearance, and encoder width readback."""
        target_w = _req_finite(
            width_mm,
            "width_mm",
            minimum=_param("pf400.jaw_min_width_mm"),
            maximum=_param("pf400.jaw_max_width_mm"),
        )
        closing = target_w < self.gripper_width_mm - EPS
        f_lo, f_hi = _param("pf400.grip_close_force_range_n") if closing else _param("pf400.grip_open_force_range_n")
        use_force = f_lo if force_n is None else _req_finite(force_n, "force_n")
        if not f_lo - EPS <= use_force <= f_hi + EPS:
            mode = "closing" if closing else "opening"
            raise ValueError(f"grip_force_n={use_force} outside {mode} range [{f_lo}, {f_hi}] N")

        if slot_max_open_width_mm is not None:
            safe_limit = float(slot_max_open_width_mm) - _param("pf400.tray_side_clearance_mm")
            if target_w > safe_limit + EPS:
                raise MotionBlocked(
                    f"Gripper width {target_w:.2f} mm exceeds tray side clearance ceiling {safe_limit:.2f} mm"
                )

        tol = _param("pf400.encoder_width_tolerance_mm")
        status = "open"
        if object_width_mm is not None:
            obj_w = _req_finite(object_width_mm, "object_width_mm", minimum=0.0)
            if closing and target_w <= obj_w + tol:
                measured = obj_w
                status = "gripped"
            elif closing and target_w > obj_w + tol:
                measured = target_w
                status = "empty_grasp"
            else:
                measured = target_w
                status = "released" if self.holding is not None else "open"
        else:
            measured = target_w
            if closing:
                status = "empty_grasp"
            elif self.holding is not None:
                held_prof = LABWARE_PROFILES.get(self.held_labware or "")
                if held_prof is not None and target_w > held_prof.target_grip_width_mm(self.held_grip_side) + tol:
                    status = "dropped"
                else:
                    status = "holding"

        old_w = self.gripper_width_mm
        self.gripper_width_mm = measured
        self.measured_width_mm = measured
        self.grip_force_n = use_force
        try:
            self._check_pose(self.joints, rail_mm=self.rail_mm, extra_obstacles=extra_obstacles)
        except MotionBlocked:
            self.gripper_width_mm = old_w
            self.measured_width_mm = old_w
            raise

        self.time_s += 0.25
        if status in ("dropped", "released"):
            self.holding = None
            self.held_labware = None
            self.held_mass_g = 0.0
        self._record_frame()
        return {
            "commanded_width_mm": round(target_w, 3),
            "measured_width_mm": round(measured, 3),
            "grip_force_n": round(use_force, 3),
            "closing": closing,
            "grasp_status": status,
        }

    def rotate_gripper(
        self,
        delta_deg: float | None = None,
        *,
        target_j4_deg: float | None = None,
        speed_pct: float = 50.0,
        extra_obstacles: Sequence[Box] = (),
    ) -> dict[str, Any]:
        """Rotate wrist axis J4 within +/-960 deg and update held A1 orientation."""
        if (delta_deg is None) == (target_j4_deg is None):
            raise ValueError("Provide exactly one of delta_deg or target_j4_deg")
        cur_j4_deg = degrees(self.joints[3])
        new_j4_deg = (
            cur_j4_deg + _req_finite(delta_deg, "delta_deg")
            if delta_deg is not None
            else _req_finite(target_j4_deg, "target_j4_deg")
        )
        lim = self.variant.j4_limit_deg
        if abs(new_j4_deg) > lim + EPS:
            raise MotionBlocked(f"J4 rotation {new_j4_deg:.2f} deg outside +/-{lim:.1f} deg")
        res = self.move_joints(
            j4_deg=new_j4_deg,
            speed_pct=speed_pct,
            extra_obstacles=extra_obstacles,
        )
        res["j4_deg"] = round(degrees(self.joints[3]), 3)
        res["a1_orientation_deg"] = round(self.a1_orientation_deg % 360.0, 3)
        return res

    def pick_carrier(
        self,
        carrier_id: str,
        labware_type: str | LabwareProfile,
        *,
        grip_width_mm: float,
        grip_force_n: float,
        grip_height_mm: float,
        grip_side: str = "short",
        mass_g: float | None = None,
        object_present: bool = True,
        a1_orientation_deg: float = 0.0,
        plate: Any = None,
    ) -> PickValidationResult:
        """Execute validated pick and update controller holding/lid state plus replay frame."""
        if self.holding is not None:
            raise MotionBlocked(f"Gripper already holds {self.holding!r}")
        res = validate_pick(
            labware_type,
            grip_width_mm=grip_width_mm,
            grip_force_n=grip_force_n,
            grip_height_mm=grip_height_mm,
            grip_side=grip_side,
            mass_g=mass_g,
            object_present=object_present,
            max_payload_g=self.variant.max_payload_g,
        )
        self.measured_width_mm = res.measured_width_mm
        if not res.ok:
            return res
        assert res.profile is not None
        self.holding = carrier_id
        self.held_labware = res.profile.name
        self.held_grip_side = grip_side
        self.held_mass_g = res.mass_g
        self.gripper_width_mm = res.measured_width_mm
        self.grip_force_n = float(grip_force_n)
        self.a1_orientation_deg = float(a1_orientation_deg) % 360.0
        if res.profile.is_lid:
            self.lid_state = "held"
            if plate is not None:
                plate_devices.set_plate_lidded(plate, False)
        elif plate is not None and bool(getattr(plate, "lidded", False)):
            self.lid_state = "on_plate"
        self.time_s += 0.25
        self._record_frame()
        return res

    def place_carrier(
        self,
        *,
        release_width_mm: float,
        expected_a1_deg: float | None = None,
        approach: str = "vertical",
        allowed_approaches: Sequence[str] = ("vertical", "along", "across"),
        slot_max_open_width_mm: float | None = None,
        plate: Any = None,
        lid_park: bool = False,
    ) -> PlaceValidationResult:
        """Execute validated placement and release held carrier or lid."""
        if self.holding is None or self.held_labware is None:
            return PlaceValidationResult(False, "nothing_held", "Gripper is empty")
        res = validate_place(
            labware_type=self.held_labware,
            release_width_mm=release_width_mm,
            grip_side=self.held_grip_side,
            expected_a1_deg=expected_a1_deg,
            actual_a1_deg=self.a1_orientation_deg,
            approach=approach,
            allowed_approaches=allowed_approaches,
            slot_max_open_width_mm=slot_max_open_width_mm,
        )
        if not res.ok:
            return res
        was_lid = LABWARE_PROFILES[self.held_labware].is_lid
        self.holding = None
        self.held_labware = None
        self.held_mass_g = 0.0
        self.gripper_width_mm = float(release_width_mm)
        self.measured_width_mm = float(release_width_mm)
        if was_lid:
            if lid_park:
                self.lid_state = "parked"
            else:
                self.lid_state = "on_plate"
                if plate is not None:
                    plate_devices.set_plate_lidded(plate, True)
        self.time_s += 0.25
        self._record_frame()
        return res

    def scan_barcode(
        self,
        plate_id: str,
        *,
        expected_barcode: str | None = None,
        barcode_present: bool = True,
        readable_orientations_deg: Sequence[float] = (0.0, 180.0),
    ) -> dict[str, Any]:
        """Simulate workcell barcode reader inspection using current carrier orientation."""
        oriented_ok = any(_angular_diff_deg(self.a1_orientation_deg, deg) <= 10.0 for deg in readable_orientations_deg)
        if not barcode_present or not oriented_ok:
            return {
                "ok": False,
                "barcode": None,
                "reason": "no_label" if not barcode_present else "barcode_orientation_unreadable",
                "a1_orientation_deg": round(self.a1_orientation_deg % 360.0, 3),
            }
        matched = expected_barcode is None or plate_id == expected_barcode
        return {
            "ok": matched,
            "barcode": plate_id,
            "reason": "ok" if matched else "barcode_mismatch",
            "a1_orientation_deg": round(self.a1_orientation_deg % 360.0, 3),
        }

    def export_replay_frames(self) -> dict[str, Any]:
        """Export the frozen ``fine_ops`` replay JSON contract shared with ``pf400_fine_replay.js``."""
        geom = self.base_geometry
        return {
            "schema_version": 1,
            "arm_asset": self.variant.asset_id,
            "rail_stroke_mm": self.rail_stroke_mm,
            "kinematics": {
                "upper_m": geom.upper_m,
                "forearm_m": geom.forearm_m,
                "tool_m": geom.tool_m,
                "rest_tcp_height_m": geom.rest_tcp_height_m,
                "bear_gap_m": geom.bear_gap_m,
                "jaw_closed_gap_m": geom.jaw_closed_gap_m,
                "jaw_open_gap_m": geom.jaw_open_gap_m,
            },
            "frames": [dict(frame, joints=list(frame["joints"])) for frame in self._frames],
        }


__all__ = [
    "ARM_VARIANTS",
    "ArmVariantSpec",
    "DoorObstacleSpec",
    "FKResult",
    "LABWARE_PROFILES",
    "LabwareProfile",
    "LinearRailSpec",
    "MotionBlocked",
    "PARAMETERS",
    "PF400FineController",
    "PickValidationResult",
    "PlaceValidationResult",
    "RAIL_MAX_SPEED_MM_S",
    "RAIL_REPEATABILITY_MM",
    "RAIL_STROKES_MM",
    "TransitSplashResult",
    "VALID_DOOR_FLAGS",
    "build_door_obstacles",
    "carrying_tool_box_for_labware",
    "compute_transit_splash",
    "effective_base_m",
    "forward_kinematics",
    "geometry_for_variant",
    "inverse_kinematics",
    "resolve_labware_profile",
    "resolve_rail_spec",
    "resolve_variant",
    "validate_pick",
    "validate_place",
]
