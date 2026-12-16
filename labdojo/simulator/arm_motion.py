"""Kinematic preflight for the workcell's PreciseFlex 400 GLB.

Scene coordinates are Y-up. The model rotates about native +Z, so positive
native yaw points from scene +X toward scene -Z.
"""

from dataclasses import dataclass, replace
from math import acos, atan2, ceil, cos, dist, hypot, isfinite, pi, radians, sin, tau


SAMPLE_SPACING_M = 0.01
GRIP_HEIGHT_M = 0.05  # Legacy TCP height above the seat.
LEGACY_PLATE_HEIGHT_M = .014  # Original collision box height for exact replay.
SBS_PLATE_SIZE_M = (.12776, .01435, .08548)  # ANSI/SLAS nominal size in scene X, Y, Z.
TCP_OFFSET_M = 0.079
LINK_M = 0.25
REST_TCP_HEIGHT_M = 0.2
PF400_MODEL_JAW_GAP_M = .116
PF400_TRAY_OPEN_GAP_M = .116
PF400_PLATE_TCP_OFFSET_M = .046
PF400_TRAY_APPROACH_M = .058
# Reserve clearance between the shoulder link and the mast beyond their shared mount.
SHOULDER_CLEARANCE_RAD = radians(80)
EPS = 1e-8


class MotionBlocked(ValueError):
    """A transfer cannot move along the configured route."""


@dataclass(frozen=True)
class Box:
    name: str
    lower: tuple
    upper: tuple

    def intersects(self, lower, upper):
        return all(
            low < bound_hi - EPS and high > bound_lo + EPS
            for low, high, bound_lo, bound_hi in zip(lower, upper, self.lower, self.upper)
        )

    def intersects_link(self, start, end, radius, height, end_radius=None):
        """Clip the link centerline against the box, padding by the local link radius."""
        low_y, high_y = height
        if low_y >= self.upper[1] - EPS or high_y <= self.lower[1] + EPS:
            return False
        first, last = 0.0, 1.0
        radius_delta = 0.0 if end_radius is None else end_radius - radius
        for axis in (0, 2):
            low, high = self.lower[axis] - radius, self.upper[axis] + radius
            delta = end[axis] - start[axis]
            # Each side of the padded box imposes a linear inequality in the link fraction.
            for gap, rate in ((low - start[axis], delta + radius_delta),
                              (start[axis] - high, -delta + radius_delta)):
                if abs(rate) < EPS:
                    if gap >= 0:
                        return False
                elif rate > 0:
                    first = max(first, gap / rate)
                else:
                    last = min(last, gap / rate)
                if first >= last:
                    return False
        return True

    def padded(self, margin):
        return Box(self.name, tuple(v - margin for v in self.lower), tuple(v + margin for v in self.upper))


@dataclass(frozen=True)
class ArmGeometry:
    """Tool bounds are relative to the TCP at the original scene -Z heading."""

    upper_m: float
    forearm_m: float
    tool_m: float
    rest_tcp_height_m: float
    lift_window_m: tuple[float, float]
    reach_window_m: tuple[float, float]
    column: Box
    base_plate: Box | None
    upper_radius_m: float
    forearm_radius_m: float
    wrist_radius_m: float | None
    upper_height_band_m: tuple[float, float]
    forearm_height_band_m: tuple[float, float]
    tool_box: Box
    j2_limit_rad: float
    j3_limit_rad: float | None
    column_clearance_m: float
    carrying_tool_box: Box | None = None
    grip_height_m: float = GRIP_HEIGHT_M
    plate_size_m: tuple[float, float, float] | None = None
    finger_box: Box | None = None
    jaw_box: Box | None = None
    tool_heading_rad: float = pi / 2
    plate_yaw_rad: float = 0.
    plate_tcp_offset_m: float = 0.
    bear_gap_m: float | None = None
    jaw_closed_gap_m: float | None = None
    jaw_open_gap_m: float | None = None
    tray_open_gap_m: float | None = None
    pad_drop_m: float = 0.
    pad_height_m: float = 0.
    pad_bear_length_m: float = .095

    def towards_plate(self, length):
        return length * cos(self.tool_heading_rad), -length * sin(self.tool_heading_rad)

    def tcp_from_plate(self, plate):
        x, y, z = plate
        if self.plate_tcp_offset_m:
            dx, dz = self.towards_plate(self.plate_tcp_offset_m)
            x, z = x - dx, z - dz
        return x, y + self.grip_height_m, z

    def plate_from_tcp(self, tcp):
        x, y, z = tcp
        if self.plate_tcp_offset_m:
            dx, dz = self.towards_plate(self.plate_tcp_offset_m)
            x, z = x + dx, z + dz
        return x, y - self.grip_height_m, z


def _pf400_geometry(upper_m, forearm_m):
    # Model joints and zero-pose mesh bounds, rounded in meters. See the PF400 model attribution.
    return ArmGeometry(
        upper_m=upper_m,
        forearm_m=forearm_m,
        tool_m=.144,
        rest_tcp_height_m=.07757 - .046,
        lift_window_m=(0., .400),
        reach_window_m=(abs(upper_m - forearm_m), upper_m + forearm_m),
        column=Box("arm.column", (-.192, .0096, -.09075), (-.0675, .679, .09075)),
        base_plate=Box("arm.base_plate", (-.201, 0., -.1175), (0., .0096, .1175)),
        upper_radius_m=.057,
        forearm_radius_m=.056,
        wrist_radius_m=.036,
        upper_height_band_m=(.086175, .15086),
        forearm_height_band_m=(.046, .08519),
        tool_box=Box("gripper", (-.067, .0085, .0635), (.067, .0451, .179)),
        jaw_box=Box("jaws", (-.0691, .0053, .0654), (.0691, .0425, .0874)),
        finger_box=Box("fingers", (-.0695, -.0113, -.0224), (.0695, .0113, .0854)),
        # Inside the manual's 93 deg: the triangle distance from the upper arm to the column is 10.47 to 10.50 mm up
        # to 90 deg, 10.42 mm at 91, 9.14 mm at 92 and about 7.8 mm at 93 (measured on the five PyLabRobot models), so
        # 90 deg keeps the 10 mm column clearance by the limit alone. The legacy set keeps 80 deg (SHOULDER_CLEARANCE_RAD).
        j2_limit_rad=radians(90),
        j3_limit_rad=radians(168),
        column_clearance_m=.010,
        # PF400 s23 grip profile from b379cf7 (labdojo/tools/pf400_limits.py).
        grip_height_m=.0213,
        plate_size_m=SBS_PLATE_SIZE_M,
        tool_heading_rad=0.,
        plate_yaw_rad=0.,
        plate_tcp_offset_m=PF400_PLATE_TCP_OFFSET_M,
        bear_gap_m=.11946,
        jaw_closed_gap_m=.0856,
        jaw_open_gap_m=.11946,
        tray_open_gap_m=PF400_TRAY_OPEN_GAP_M,
        pad_drop_m=.0113,
        pad_height_m=.0226,
        pad_bear_length_m=.016,
    )


GEOMETRIES = {
    "legacy": ArmGeometry(
        upper_m=LINK_M,
        forearm_m=LINK_M,
        tool_m=TCP_OFFSET_M,
        rest_tcp_height_m=REST_TCP_HEIGHT_M,
        lift_window_m=(.06 - REST_TCP_HEIGHT_M, .45 - REST_TCP_HEIGHT_M),
        reach_window_m=(.095, .499),
        column=Box("arm.column", (-.115, .04, -.062), (-.002, .682, .062)),
        base_plate=None,
        upper_radius_m=.055,
        forearm_radius_m=.052,
        wrist_radius_m=None,
        upper_height_band_m=(.035, .114),
        forearm_height_band_m=(.105, .197),
        tool_box=Box("gripper", (-.084, -GRIP_HEIGHT_M, -.026), (.084, .169, .121)),
        j2_limit_rad=SHOULDER_CLEARANCE_RAD,
        j3_limit_rad=None,
        column_clearance_m=0.,
        carrying_tool_box=Box("gripper", (-.078, -GRIP_HEIGHT_M, -.026), (.078, .169, .121)),
        grip_height_m=GRIP_HEIGHT_M,
    ),
    "pf400_standard": _pf400_geometry(.225, .210),
    "pf400_extended": _pf400_geometry(.302, .289),
}
# The earlier opt-in names remain accepted by saved layouts.
GEOMETRIES.update({f"{name}_side_grip": GEOMETRIES[name]
                   for name in ("pf400_standard", "pf400_extended")})


def angle_near(angle, reference):
    return reference + (angle - reference + pi) % tau - pi


def _tray_approach(port):
    x, y, z = port["position_m"]
    return [*port.get("approach_m", []), [x, y + PF400_TRAY_APPROACH_M, z]]


def transfer_commands(home, source, target, via, *, direct=False, geometry=GEOMETRIES["legacy"], grip_height_m=None):
    if grip_height_m is not None:
        geometry = replace(geometry, grip_height_m=grip_height_m)

    def move(point):
        return {"action": "move_tcp", "position_m": list(geometry.tcp_from_plate(point))}

    use_tray = geometry.tray_open_gap_m is not None
    source_tray = use_tray and source.get("asset_port") == "tray"
    target_tray = use_tray and target.get("asset_port") == "tray"
    source_approach = _tray_approach(source) if source_tray else source.get("approach_m", [])
    target_approach = _tray_approach(target) if target_tray else target.get("approach_m", [])
    carry = [] if direct else [*reversed(source_approach), *via, *target_approach]
    commands = [*(move(point) for point in source_approach)]
    if source_tray:
        commands.append({"action": "set_gripper", "gap_m": geometry.tray_open_gap_m})
    commands.extend([
        move(source["position_m"]),
        {"action": "close_gripper"},
        *(move(point) for point in carry),
        move(target["position_m"]),
    ])
    if target_tray:
        commands.append({"action": "open_gripper", "gap_m": geometry.tray_open_gap_m})
        commands.append(move(target_approach[-1]))
        commands.append({"action": "set_gripper", "gap_m": geometry.jaw_open_gap_m})
        commands.extend(move(point) for point in reversed(target_approach[:-1]))
    else:
        commands.append({"action": "open_gripper"})
        commands.extend(move(point) for point in reversed(target_approach))
    commands.append(move(home))
    return commands


class PreciseFlexMotion:
    def __init__(self, base, config, obstacles, *, yaw_rad=0.0):
        name = config.get("geometry", "legacy")
        if not isinstance(name, str) or name not in GEOMETRIES:
            raise ValueError(f"unknown arm geometry: {name!r}")
        self.geometry = GEOMETRIES[name]
        self.base = base
        self.yaw = yaw_rad
        self.yaw_cos, self.yaw_sin = cos(yaw_rad), sin(yaw_rad)
        self.home = config["home_plate_m"]
        self.elbow_sign = config["elbow_sign"]
        if type(self.elbow_sign) is not int or self.elbow_sign not in (-1, 1):
            raise ValueError("elbow_sign must be -1 or 1")
        self.obstacles = obstacles
        # Leave the measured box on the geometry and use its padded bounds for preflight.
        self.column = self.geometry.column.padded(self.geometry.column_clearance_m)
        self.home_joints = self.solve(self.home)
        self.check(self.home, self.home_joints, carrying=False)

    def solve(self, plate, previous=None):
        geometry = self.geometry
        x, tcp_y, z = geometry.tcp_from_plate(plate)
        bx, by, bz = self.base
        legacy = geometry is GEOMETRIES["legacy"]
        if geometry.tool_heading_rad == pi / 2:
            wrist_x, wrist_y = x - bx, bz - (z + geometry.tool_m)
        else:
            dx, dz = geometry.towards_plate(geometry.tool_m)
            wrist_x, wrist_y = (x - dx) - bx, bz - (z - dz)
        rest_height = geometry.rest_tcp_height_m
        lift = tcp_y - by - rest_height
        min_lift, max_lift = geometry.lift_window_m
        if legacy:
            # The original window was compared in TCP height coordinates.
            in_lift_window = min_lift + rest_height <= lift + rest_height <= max_lift + rest_height
        else:
            in_lift_window = min_lift - EPS <= lift <= max_lift + EPS
            lift = min(max_lift, max(min_lift, lift))
        if not in_lift_window:
            raise MotionBlocked(f"vertical reach: {tuple(round(v, 3) for v in plate)}")
        radius = hypot(wrist_x, wrist_y)
        min_radius, max_radius = geometry.reach_window_m
        reach_tolerance = 0.0 if legacy else EPS
        if not min_radius - reach_tolerance <= radius <= max_radius + reach_tolerance:
            raise MotionBlocked(f"horizontal reach: {tuple(round(v, 3) for v in plate)}")
        upper, forearm = geometry.upper_m, geometry.forearm_m
        cos_elbow = (radius**2 - (upper**2 + forearm**2)) / (2 * upper * forearm)
        elbow = self.elbow_sign * acos(min(1., max(-1., cos_elbow)))
        # For legacy links, both arguments of the second atan2 scale exactly by 0.25.
        shoulder = atan2(wrist_y, wrist_x) - atan2(forearm * sin(elbow), upper + forearm * cos(elbow)) - self.yaw
        shoulder = angle_near(shoulder, previous[1] if previous else 0.0)
        wrist = geometry.tool_heading_rad - self.yaw - shoulder - elbow
        return (lift, shoulder, elbow, wrist)

    def mount_point(self, point):
        x, y, z = (value - base for value, base in zip(point, self.base))
        return (x * self.yaw_cos - z * self.yaw_sin, y, x * self.yaw_sin + z * self.yaw_cos)

    def column_intersects(self, lower, upper):
        return self._mount_box_intersects(self.column, lower, upper)

    def _mount_box_intersects(self, box, lower, upper):
        center = self.mount_point(tuple((lo + hi) / 2 for lo, hi in zip(lower, upper)))
        hx, hy, hz = ((hi - lo) / 2 for lo, hi in zip(lower, upper))
        c, s = abs(self.yaw_cos), abs(self.yaw_sin)
        half = (c * hx + s * hz, hy, s * hx + c * hz)
        return box.intersects(tuple(v - r for v, r in zip(center, half)),
                              tuple(v + r for v, r in zip(center, half)))

    def check(self, plate, joints, *, carrying, grip=None, extra_obstacles=()):
        geometry = self.geometry
        x, y, z = plate
        bx, by, bz = self.base
        _, shoulder, elbow_angle, _ = joints
        j2_tolerance = 0.0 if geometry is GEOMETRIES["legacy"] else EPS
        if abs(angle_near(shoulder, 0)) > geometry.j2_limit_rad + j2_tolerance:
            raise MotionBlocked("upper arm collision with arm.column")
        if geometry.j3_limit_rad is not None and abs(elbow_angle) > geometry.j3_limit_rad + EPS:
            raise MotionBlocked("J3 joint limit")
        shoulder += self.yaw
        tcp_x, tcp_y, tcp_z = geometry.tcp_from_plate(plate)
        elbow = (bx + geometry.upper_m * cos(shoulder), tcp_y, bz - geometry.upper_m * sin(shoulder))
        if geometry.tool_heading_rad == pi / 2:
            wrist = (x, tcp_y, z + geometry.tool_m)
        else:
            dx, dz = geometry.towards_plate(geometry.tool_m)
            wrist = (tcp_x - dx, tcp_y, tcp_z - dz)
        upper_height = tuple(tcp_y + v for v in geometry.upper_height_band_m)
        forearm_height = tuple(tcp_y + v for v in geometry.forearm_height_band_m)
        upper_arm = ((bx, tcp_y, bz), elbow, geometry.upper_radius_m, upper_height)
        forearm = (elbow, wrist, geometry.forearm_radius_m, forearm_height, geometry.wrist_radius_m)
        tool_bounds = tuple(self.tool_bounds((tcp_x, tcp_y, tcp_z), carrying, y, grip=grip))
        if geometry.plate_size_m is None:
            half_width, height, half_depth = .064, LEGACY_PLATE_HEIGHT_M, .043
        else:
            width, height, depth = geometry.plate_size_m
            c, s = abs(cos(geometry.plate_yaw_rad)), abs(sin(geometry.plate_yaw_rad))
            half_width, half_depth = (c * width + s * depth) / 2, (s * width + c * depth) / 2
        plate_lower = (x - half_width, y, z - half_depth)
        plate_upper = (x + half_width, y + height, z + half_depth)
        obstacles = (*self.obstacles, *extra_obstacles) if extra_obstacles else self.obstacles
        for box in obstacles:
            if box.intersects_link(*upper_arm):
                raise MotionBlocked(f"upper arm collision with {box.name}")
        for box in obstacles:
            if box.intersects_link(*forearm):
                raise MotionBlocked(f"forearm collision with {box.name}")
            if any(box.intersects(*bounds) for bounds in tool_bounds):
                raise MotionBlocked(f"gripper collision with {box.name}")
            if carrying and box.intersects(plate_lower, plate_upper):
                raise MotionBlocked(f"plate collision with {box.name}")
        if self.column.intersects_link(self.mount_point(elbow), self.mount_point(wrist), geometry.forearm_radius_m,
                                       tuple(v - by for v in forearm_height), geometry.wrist_radius_m):
            raise MotionBlocked("forearm collision with arm.column")
        if any(self.column_intersects(*bounds) for bounds in tool_bounds):
            raise MotionBlocked("gripper collision with arm.column")
        if carrying and self.column_intersects(plate_lower, plate_upper):
            raise MotionBlocked("plate collision with arm.column")
        if geometry.base_plate is not None:
            # At minimum lift both links are above the base plate.
            if any(self._mount_box_intersects(geometry.base_plate, *bounds) for bounds in tool_bounds):
                raise MotionBlocked("gripper collision with arm.base_plate")
            if carrying and self._mount_box_intersects(geometry.base_plate, plate_lower, plate_upper):
                raise MotionBlocked("plate collision with arm.base_plate")

    def tool_bounds(self, tcp, carrying, plate_y, grip=None):
        geometry = self.geometry
        if geometry.jaw_box is None:
            tool_box = (geometry.carrying_tool_box if carrying else None) or geometry.tool_box
            lower = tuple(v + offset for v, offset in zip(tcp, tool_box.lower))
            if geometry is GEOMETRIES["legacy"]:
                lower = (lower[0], plate_y, lower[2])
            yield lower, tuple(v + offset for v, offset in zip(tcp, tool_box.upper))
            if box := geometry.finger_box:
                yield tuple(tuple(v + offset for v, offset in zip(tcp, corner))
                            for corner in (box.lower, box.upper))
            return

        yaw = geometry.tool_heading_rad - pi / 2
        c, s = cos(yaw), sin(yaw)
        x, y, z = tcp
        base_gap = geometry.bear_gap_m if geometry.bear_gap_m is not None else PF400_MODEL_JAW_GAP_M
        amount = float(carrying) if grip is None else grip
        gap = geometry.jaw_open_gap_m + (geometry.jaw_closed_gap_m - geometry.jaw_open_gap_m) * amount
        inset = (base_gap - gap) / 2
        for box, pad_inset in ((geometry.tool_box, 0.), (geometry.jaw_box, inset), (geometry.finger_box, inset)):
            lo, hi = box.lower, box.upper
            points = [(x + u * c + v * s, z - u * s + v * c)
                      for u in (lo[0] + pad_inset, hi[0] - pad_inset) for v in (lo[2], hi[2])]
            yield (min(p[0] for p in points), y + lo[1], min(p[1] for p in points)), (
                max(p[0] for p in points), y + hi[1], max(p[1] for p in points))

    def _grip_for_gap(self, gap_m):
        geometry = self.geometry
        if geometry.jaw_closed_gap_m is None or geometry.jaw_open_gap_m is None:
            raise MotionBlocked("gap_m is not supported for this arm geometry")
        if type(gap_m) not in (int, float) or not isfinite(gap_m):
            raise MotionBlocked("gap_m must be a finite number in meters")
        if not geometry.jaw_closed_gap_m - EPS <= gap_m <= geometry.jaw_open_gap_m + EPS:
            raise MotionBlocked(f"gap_m {gap_m} outside [{geometry.jaw_closed_gap_m}, {geometry.jaw_open_gap_m}]")
        span = geometry.jaw_open_gap_m - geometry.jaw_closed_gap_m
        if span <= EPS:
            return 0.0
        return min(1.0, max(0.0, (geometry.jaw_open_gap_m - gap_m) / span))

    def plan(self, source, target, commands, *, extra_obstacles=(), tray_ports=()):
        if not isinstance(commands, list) or not 1 <= len(commands) <= 64:
            raise MotionBlocked("arm_commands must be a list of 1 to 64 commands")
        if extra_obstacles:
            self.check(self.home, self.home_joints, carrying=False, extra_obstacles=extra_obstacles)
        frames = [dict(t=0.0, joints=self.home_joints, grip=0.0)]
        current = self.home
        current_grip = 0.0
        travelled = 0.0
        grasp_at = release_at = None
        carry_path = []
        for command in commands:
            if not isinstance(command, dict):
                raise MotionBlocked("each arm command must be an object")
            action = command.get("action")
            carrying = grasp_at is not None and release_at is None
            if action == "set_gripper":
                if carrying:
                    raise MotionBlocked("set_gripper requires an unloaded gripper")
                new_grip = self._grip_for_gap(command.get("gap_m"))
                travelled += .035
                self.check(current, frames[-1]["joints"], carrying=False, grip=new_grip,
                           extra_obstacles=extra_obstacles)
                frames.append(dict(t=travelled, joints=frames[-1]["joints"], grip=new_grip))
                current_grip = new_grip
                continue
            if action in ("close_gripper", "open_gripper"):
                closing = action == "close_gripper"
                if closing and (grasp_at is not None or dist(current, source) > EPS):
                    raise MotionBlocked("close_gripper requires the source handoff pose")
                if not closing and (not carrying or dist(current, target) > EPS):
                    raise MotionBlocked("open_gripper requires the loaded gripper at the target handoff pose")
                new_grip = (self._grip_for_gap(command["gap_m"])
                            if not closing and "gap_m" in command else float(closing))
                release_start = travelled
                travelled += .035  # visual time budget for finger opening or closing
                self.check(current, frames[-1]["joints"], carrying=closing, grip=new_grip,
                           extra_obstacles=extra_obstacles)
                frames.append(dict(t=travelled, joints=frames[-1]["joints"], grip=new_grip))
                current_grip = new_grip
                if closing:
                    grasp_at = travelled
                    carry_path.append(current)
                else:
                    release_at = release_start if self.geometry.jaw_box is not None else travelled
                continue
            if action != "move_tcp":
                raise MotionBlocked(f"unknown arm command: {action}")
            point = command.get("position_m")
            if not isinstance(point, list) or len(point) != 3 or any(
                type(value) not in (int, float) or not isfinite(value) for value in point
            ):
                raise MotionBlocked("move_tcp requires finite XYZ coordinates in meters")
            end = self.geometry.plate_from_tcp(point)
            length = dist(current, end)
            if length <= EPS:
                continue
            if tray_ports and hypot(end[0] - current[0], end[2] - current[2]) > EPS:
                for seat in tray_ports:
                    if min(current[1], end[1]) < seat[1] + PF400_TRAY_APPROACH_M - EPS and (
                        hypot(current[0] - seat[0], current[2] - seat[2]) < .15
                        or hypot(end[0] - seat[0], end[2] - seat[2]) < .15
                    ):
                        raise MotionBlocked("horizontal move below reader.open_tray approach height")
            intervals = ceil(length / SAMPLE_SPACING_M)
            for step in range(1, intervals + 1):
                ratio = step / intervals
                plate = [a + ratio * (b - a) for a, b in zip(current, end)]
                joints = self.solve(plate, frames[-1]["joints"])
                try:
                    self.check(plate, joints, carrying=carrying, grip=current_grip, extra_obstacles=extra_obstacles)
                except MotionBlocked as error:
                    sampled = tuple(round(value, 3) for value in plate)
                    raise MotionBlocked(f"{error} at {sampled}") from error
                frames.append(dict(t=travelled + length * ratio, joints=joints, grip=current_grip))
            travelled += length
            current = end
            if carrying and length > EPS:
                carry_path.append(end)
        if release_at is None or dist(current, self.home) > EPS:
            raise MotionBlocked("a transfer must release at the destination and return to the home pose")
        for frame in frames:
            frame["t"] /= travelled
        frames[-1]["t"] = 1.0
        trajectory = {
            "grasp_at": grasp_at / travelled, "release_at": release_at / travelled,
            "grip_height_m": self.geometry.grip_height_m, "frames": frames, "carry_path_m": carry_path,
        }
        if self.geometry.plate_size_m is not None:
            trajectory["plate_size_m"] = self.geometry.plate_size_m
        if self.geometry.jaw_box is not None:
            for key in ("tool_heading_rad", "plate_yaw_rad", "plate_tcp_offset_m",
                        "bear_gap_m", "jaw_closed_gap_m", "jaw_open_gap_m"):
                trajectory[key] = getattr(self.geometry, key)
        return trajectory
