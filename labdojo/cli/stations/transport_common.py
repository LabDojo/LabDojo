"""阶段 4 转运耗时模型的参数与来源。"""

from collections.abc import Mapping
from math import ceil

from labdojo.simulator.labware import CARRIER_FORMATS, FAMILY_CARRIER_FORMATS, SBS_RACK_FORMATS

from ..errors import StationFault

TRANSPORT_PARAMETERS = {
    "transport.pf400.tcp_speed_m_s": {
        "value": 0.5, "unit": "m/s", "evidence": "spec",
        "source": "docs/surveys/transport_survey.md 第 1 节，导轨上的机械臂：PF400 TCP 典型 500 mm/s。"
                  "见 transport_assets.toml 的 rail_arm.specifications.arm_tcp_speed_mm_s。",
        "note": "按恒速平均使用是模型假设，不含加减速。",
        "affects": "PF400 类机械臂的搬板耗时",
    },
    "transport.pf400.gripper_action_s": {
        "value": 0.5, "unit": "s", "evidence": "assumption",
        "source": "缺少真机动作计时，给每次夹爪开合分配固定耗时。"
                  "arm_motion.PreciseFlexMotion.plan 的 0.035 m 仅用于动画预算。",
        "affects": "搬板和取板失败中的夹爪开合耗时",
    },
    "transport.rail.carriage_speed_m_s": {
        "value": 0.75, "unit": "m/s", "evidence": "spec",
        "source": "docs/surveys/transport_survey.md 第 1 节，导轨上的机械臂：滑车最高 750 mm/s。"
                  "见 transport_assets.toml 的 rail_arm.specifications.rail_max_speed_mm_s。",
        "note": "按最高速恒速使用是模型假设。",
        "affects": "滑车到起点及工位间运行耗时",
    },
    "transport.rail.stroke_m": {
        "value": 1.5, "unit": "m", "evidence": "spec",
        "source": "docs/surveys/transport_survey.md 第 1 节列出 1.0、1.5、2.0 m 选项。"
                  "本配置见 transport_assets.toml 的 rail_arm.specifications.rail_stroke_mm。",
        "affects": "导轨滑车可达范围",
    },
    "transport.rail.stall_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "docs/design/cli_stage4_transport_design.md 第 4.5 节规定中途停在两站中点。",
        "affects": "滑车故障时的位置和耗时",
    },
    "transport.rail.sealer_station_mm": {
        "value": 1245, "unit": "mm", "evidence": "assumption",
        "source": "CLI 导轨布局的 a4S 示教点，按标准 PF400 在载板位的逆解和交接路径选定。",
        "affects": "a4S 的交接可达性和站间行驶时长",
    },
    "transport.rail.sealer_z_m": {
        "value": -0.255, "unit": "m", "evidence": "assumption",
        "source": "CLI 导轨布局将展示中的 a4S 沿 z 移到读板仪外壳前方，以保留在导轨上的站序和取放净空。",
        "affects": "a4S 载板位和交接路径",
    },
    "transport.rail.carry_offset_m": {
        "value": (0.190, 0.250, -0.135), "unit": "m", "evidence": "assumption",
        "source": "CLI 导轨布局在三站共用同一个相对臂座的载板姿态，按标准 PF400 的逆解和净空选定。",
        "affects": "三站机械臂取放路径及其耗时",
    },
    "transport.hotel.handler_s": {
        "value": 12.0, "unit": "s", "evidence": "assumption",
        "source": "LiCONiC StoreX 手册 STX_V0713 p. 27 给 STX40 UHS 选配单次最长约 12 s。"
                  "标准机构耗时未列出，仿真以选配值作为固定耗时。见 transport_assets.toml 的 plate_hotel.fidelity。",
        "affects": "存板、取板和恢复耗时",
    },
    "transport.hotel.jam_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "缺少卡板时点数据，模型将卡板事件安排在取放过程的一半。",
        "affects": "卡板前已消耗的取放耗时",
    },
    "transport.mover.speed_m_s": {
        "value": 0.5, "unit": "m/s", "evidence": "assumption",
        "source": "docs/design/transport_line_design.md 第 2 节和 tools/maglev_schedule.py 的 ESTIMATE_SPEED_M_S。"
                  "从厂商上限 3 m/s 下调到演示速度，以减少敞口板溅液。",
        "affects": "平面台和流水线动子的行驶耗时",
    },
    "transport.mover.stop_s": {
        "value": 1.0, "unit": "s", "evidence": "assumption",
        "source": "docs/design/transport_line_design.md 第 2 节和 tools/maglev_schedule.py 的 STOP_S。"
                  "每次停靠追加固定时间。",
        "affects": "平面台和流水线动子的停靠耗时",
    },
    "transport.mover.tile_pitch_m": {
        "value": 0.24, "unit": "m", "evidence": "assumption",
        "source": "transport_assets.toml 的 planar_motor_platform.fidelity 记录 240 mm 演示地砖，"
                  "参照 Planar Motor 3-Series。见 tools/maglev_schedule.py 的 TILE_PITCH_M。",
        "affects": "从格数换算出的动子行驶距离和耗时",
    },
    "transport.mover.stop_fraction": {
        "value": 0.5, "unit": "1", "evidence": "assumption",
        "source": "缺少故障停靠位置数据，模型将动子故障安排在路径中点。",
        "affects": "动子故障时的位置和已消耗时间",
    },
    "transport.mover.tick_s": {
        "value": 0.5, "unit": "s", "evidence": "assumption",
        "source": "docs/design/cli_stage4_transport_design.md 第 3 节，固定路径耗时按 0.5 s 向上取整。",
        "affects": "动子行驶和故障停靠的准入与结算耗时",
    },
    "transport.planar.grid_tiles": {
        "value": (3, 3), "unit": "tiles", "evidence": "assumption",
        "source": "transport_assets.toml 的 planar_motor_platform.specifications.stator_layout_tiles；这是项目布局，不是厂商限制。",
        "affects": "平面台的固定路径和格占用范围",
    },
    "transport.planar.mover_count": {
        "value": 4, "unit": "movers", "evidence": "assumption",
        "source": "transport_assets.toml 的 planar_motor_platform.specifications.mover_count；只为本场景配四个动子。",
        "affects": "平面台的占用和板交接",
    },
    "transport.planar.dock_plate_y_m": {
        "value": 0.206, "unit": "m", "evidence": "assumption",
        "source": "transport_assets.toml 的 planar_motor_platform.fidelity 记录 206 mm；CLI 将该参考高度独立用于停靠位。",
        "affects": "平台 PF400 在停靠位的取放逆解和路程",
    },
    "transport.planar.arm_mount_m": {
        "value": (-0.22, 0.0, -0.06), "unit": "m", "evidence": "assumption",
        "source": "CLI 平面台安装点，按四个交接板位的标准 PF400 逆解和净空选定。",
        "affects": "四处交接的可达和碰撞范围",
    },
    "transport.planar.arm_home_m": {
        "value": (0.1, 0.38, -0.05), "unit": "m", "evidence": "assumption",
        "source": "CLI 平面台在四个交接点之间共用的 PF400 载板位，按正装和净空选定。",
        "affects": "PF400 交接路径及其耗时",
    },
    "transport.planar.reader_mount_m": {
        "value": (0.495, 0.184, -0.31726), "unit": "m", "evidence": "assumption",
        "source": "CLI 平面台的 CLARIOstar Plus 安装点，保留转运布局的托盘偏移并按交接净空选定。",
        "affects": "读板仪交接的可达和耗时",
    },
    "transport.planar.imager_nest_m": {
        "value": (0.04, 0.29, -0.46), "unit": "m", "evidence": "assumption",
        "source": "CLI 平面台的 RGB 成像仪交接位，按标准 PF400 逆解和托板支撑代理选定。",
        "affects": "成像仪交接的可达和耗时",
    },
    "transport.maglev.arm_home_offset_m": {
        "value": (0.25, 0.32, 0.0), "unit": "m", "evidence": "assumption",
        "source": "CLI 名义待机板参考点，相对 a190c07 装配清单的臂座，按各臂的正装角旋转。"
                  "用于 PF400 路径计时，装配动画的关节轨迹由产线另行校验。",
        "affects": "线路交接及夹爪恢复路线的耗时",
    },
    "transport.maglev.vertical_approach_m": {
        "value": 0.04, "unit": "m", "evidence": "assumption",
        "source": "a190c07 的 tools/build_maglev_line.py 中 DOCK_CLEAR_MM，CLI 用作普通交接位的名义进出高度。",
        "affects": "线体停靠位和普通仪器交接端的竖直进出耗时",
    },
    "transport.maglev.dock_plate_y_m": {
        "value": 0.206, "unit": "m", "evidence": "assumption",
        "source": "a190c07 的 tools/build_maglev_line.py 中 SEAT_H，线体动子上的板底高度。",
        "affects": "线体停靠位和动子的板参考高度",
    },
    "transport.maglev.a4s_seat_m": {
        "value": (0.0, 0.028, 0.30188), "unit": "m", "evidence": "assumption",
        "source": "a190c07 的 tools/maglev_stations.py 中 a4s.seat.point_m 合同，包含名义抽屉行程。",
        "affects": "a4S 交接路径的板参考点",
    },
    "transport.maglev.centrifuge_seat_m": {
        "value": (-0.135, 0.286, -0.045), "unit": "m", "evidence": "assumption",
        "source": "a190c07 的 tools/maglev_stations.py 中 centrifuge.seat.point_m 合同，使用装配中的索引姿态。",
        "affects": "5910 Ri 交接路径的板参考点",
    },
    "transport.maglev.centrifuge_approach_m": {
        "value": 0.074, "unit": "m", "evidence": "assumption",
        "source": "a190c07 线体声明的离心机净空高 0.34 m，加 SEAT_CLEAR_MM 的 0.02 m，再减本地板底 0.286 m。",
        "affects": "5910 Ri 的竖直进出耗时",
    },
}


def rail_stroke_mm():
    return TRANSPORT_PARAMETERS["transport.rail.stroke_m"]["value"] * 1000


def rail_travel_s(start_mm, end_mm):
    speed = TRANSPORT_PARAMETERS["transport.rail.carriage_speed_m_s"]["value"]
    return abs(end_mm - start_mm) / (1000 * speed)


def mover_leg_s():
    pitch = TRANSPORT_PARAMETERS["transport.mover.tile_pitch_m"]["value"]
    speed = TRANSPORT_PARAMETERS["transport.mover.speed_m_s"]["value"]
    return pitch / speed


def mover_travel_s(legs, *, stopped=False):
    if legs == 0 and not stopped:
        return 0.0
    stop = TRANSPORT_PARAMETERS["transport.mover.stop_s"]["value"]
    tick = TRANSPORT_PARAMETERS["transport.mover.tick_s"]["value"]
    return ceil((legs * mover_leg_s() + stop) / tick) * tick


SBS_FOOTPRINT_OPT_IN_PARAMETER = "require_sbs_footprint"
SBS_REQUIRED_FOOTPRINT = "sbs"
SBS_FOOTPRINT_GUARD_ENABLED = True
SBS_RECOMMENDED_RACKS = ("sbs_vial_rack_48", "sbs_tube_rack_24", "sbs_pan_tray")
SBS_MOVER_ASSETS = (
    "maglev_line",
    "planar_motor_platform",
    "pf400_z750",
    "pf400_z1160",
    "pf400_ext_z1160",
)
_EXTRA_KNOWN_FOOTPRINTS = {
    "gridion_flow_cell": "flow_cell",
    "vial_12mm": "vial",
    "icpms_tube_15ml": "tube",
    "tin_capsule": "pan",
    "toc_vial_40ml": "vial",
    "spe_vial_4ml": "vial",
}


def resolve_carrier_footprint(carrier_or_format):
    """Resolve the physical carrier footprint string from a format name, public view, or Carrier."""
    if isinstance(carrier_or_format, Mapping):
        explicit = carrier_or_format.get("footprint")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        fmt_name = carrier_or_format.get("format")
    elif isinstance(carrier_or_format, str):
        fmt_name = carrier_or_format
    else:
        explicit = getattr(carrier_or_format, "footprint", None)
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        spec = getattr(carrier_or_format, "format_spec", None)
        spec_fp = getattr(spec, "footprint", None)
        if isinstance(spec_fp, str) and spec_fp.strip():
            return spec_fp.strip()
        fmt_name = getattr(carrier_or_format, "format", None)

    if not isinstance(fmt_name, str) or not fmt_name.strip():
        return None
    key = fmt_name.strip()
    if key in CARRIER_FORMATS:
        return CARRIER_FORMATS[key].footprint
    if key in SBS_RACK_FORMATS:
        return SBS_RACK_FORMATS[key].footprint
    for table in FAMILY_CARRIER_FORMATS.values():
        if key in table:
            return table[key].footprint
    return _EXTRA_KNOWN_FOOTPRINTS.get(key)


def sbs_footprint_opt_in_enabled(view_or_parameters):
    """Return True strictly when opt-in ``require_sbs_footprint = True`` is configured."""
    if not isinstance(view_or_parameters, Mapping):
        return False
    params = view_or_parameters.get("parameters") if "parameters" in view_or_parameters else view_or_parameters
    return isinstance(params, Mapping) and params.get(SBS_FOOTPRINT_OPT_IN_PARAMETER) is True


def require_sbs_footprint(view, plate, *, opt_in=None):
    """Enforce ``footprint == 'sbs'`` on movers when opt-in is enabled.

    Default (opt-in off) is a strict no-op preserving 100% legacy behavior. When enabled,
    accepts SBS-footprint carriers (e.g., microplate_96, microplate_384, sbs_vial_rack_48,
    sbs_tube_rack_24, sbs_pan_tray) and rejects bare vial/tube/pan/cartridge/flow_cell
    carriers with an S2-clean public ``WrongFormat`` StationFault and zero hidden leakage.
    """
    enabled = sbs_footprint_opt_in_enabled(view) if opt_in is None else (opt_in is True)
    if not enabled or not SBS_FOOTPRINT_GUARD_ENABLED:
        return
    footprint = resolve_carrier_footprint(plate)
    if footprint == SBS_REQUIRED_FOOTPRINT:
        return
    carrier_id = plate.get("id", "carrier") if isinstance(plate, Mapping) else getattr(plate, "id", "carrier")
    fmt = plate.get("format", "unknown") if isinstance(plate, Mapping) else getattr(plate, "format", "unknown")
    mover = view.get("device", "mover") if isinstance(view, Mapping) else "mover"
    raise StationFault(
        "WrongFormat",
        (
            f"Carrier {carrier_id!r} (format {fmt!r}, footprint {footprint or 'unknown'!r}) "
            f"does not match required footprint {SBS_REQUIRED_FOOTPRINT!r} for mover {mover!r}."
        ),
        f"place the carrier into an SBS rack ({', '.join(SBS_RECOMMENDED_RACKS)}) before transport",
    )
