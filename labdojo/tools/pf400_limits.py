"""PreciseFlex 400 joint limits for the display assets, the arm model's profile, and the checks every transport
generator and test runs.

Documented (Brooks PF400 product specification 612736): J2 shoulder +-93 deg, J3 elbow +-168 deg, J4 wrist +-960 deg,
Z stroke 400 mm (750 and 1160 mm options). The project is stricter on J2: simulator/arm_motion.py keeps the shoulder
within +-80 deg (SHOULDER_CLEARANCE_RAD) so the upper arm clears the column. The vertical range is the model's
(Profile.lift_range_m, lift from the file's zero): the old file keeps arm_motion.solve's range (shoulder axis 60 to
450 mm above the base, inside the 400 mm stroke), the PyLabRobot modules their column's stroke from the bottom.

The arm model is a replaceable module. Nothing here or in the generators and tests may depend on its meshes: a model
is described by a Profile (node names of its base, joints, tool point, fingers and column, and its up axis), keyed by
the model file in PROFILES; the kinematic sizes (shoulder height, link lengths, tool length) are read from the
positions of its joint nodes at the file's zero (kinematics()). A new arm model needs one PROFILES entry.

Joint values are read from joint positions in the arm's own frame (the profile's root node), so they do not depend on
how a generator splits a joint into staging nodes. At the file's zero every link lies along +X of that frame. So:

  lift = shoulder axis height above the base - its height at the file's zero
  J2   = direction of shoulder -> elbow, from +X, counterclockwise about the up axis
  J3   = direction of elbow -> wrist relative to the upper arm
  J4   = direction of wrist -> tool point relative to the forearm (one turn only: positions cannot count turns)

For the legacy file (models/chemlab-assets/preciseflex_400.glb, Z up) the zero has the shoulder axis 200 mm above the
base and the elbow, wrist and tool point 250, 500 and 579 mm along +X.
"""

from dataclasses import dataclass
from functools import lru_cache
from math import atan2, degrees, pi, radians

from labdojo.simulator.arm_motion import SHOULDER_CLEARANCE_RAD

SPEC = "Brooks PF400 product specification 612736: J2 +-93 deg, J3 +-168 deg, J4 +-960 deg, Z stroke 400 mm"
J2_LIMIT_RAD = SHOULDER_CLEARANCE_RAD  # project column clearance, stricter than the documented 93 deg
J3_LIMIT_RAD = radians(168)
COLUMN_CLEARANCE_M = .010  # upper arm to column, the line design's self clearance
TOLERANCE_RAD = radians(.001)
TOLERANCE_M = 1e-6
FINGER_AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
TRAY_ENTRIES = ("along", "across", "vertical")
BEAR_DEPTH_M = .0005  # a face point within 0.5 mm of the pad's innermost point bears on a held plate (E11 lateral gap)
BEAR_BAND_M = .004  # pads' lowest 4 mm: the part that meets an SBS plate side (14.35 mm) held 10 mm above its bottom
PAD_SEAT_CLEARANCE_M = .010  # pads' lowest point above the plate bottom while held (clears the seat's locators)


@dataclass(frozen=True)
class Profile:
    """Node names of an arm model; `up` is the axis of its root frame that points up ("x", "y" or "z")."""
    root: str
    lift: str
    shoulder: str
    elbow: str
    wrist: str
    tool: str
    fingers: tuple
    column: tuple  # nodes whose meshes form the fixed column (the upper arm must clear them)
    coaxial: tuple = ()  # joint housings on the shoulder axis that turn inside the column's footprint by design
    gripper: str = ""  # gripper node name
    pads: tuple = ()  # finger mesh nodes (without _frame)
    up: str = "z"
    j2_limit_rad: float = J2_LIMIT_RAD  # J2 shoulder limit; defaults to +-80 deg
    lift_range_m: tuple = (0.0, .400)  # lift from the file's zero, lowest and highest (the column's stroke)
    column_clearance: bool = True  # False: the model's upper arm overlaps its column even at zero, so the column
    # clearance cannot be measured on it (tests/arm_clearance.py) and the joint limits stand in for that check
    finger_axis: tuple = (0, 1, 0)  # the finger frames' opening axis in their parent's frame: the first finger moves
    # along +axis to open, the second along -axis
    finger_gap_m: float = .116  # narrowest gap between the pads' inner faces at the file's zero (along finger_axis)
    bear_gap_m: float = .116  # gap at the file's zero within the bearing band (BEAR_BAND_M above the pads' lowest
    # point, where the pads meet a held plate's sides); wider than finger_gap_m when the faces are recessed there
    pad_drop_m: float = .040  # lowest pad point below the tool point at the file's zero (along the up axis)
    pad_height_m: float = .080  # pad height along the up axis (the band that can bear on a plate's side)
    pad_bear_length_m: float = .095  # length along the tool axis of the pad face that bears on a held plate: the
    # parts of the face within BEAR_DEPTH_M of its innermost point, inside the bearing band (summed over segments)
    # Grip convention, shared by the transport generators and the simulation (one set per arm model):
    grip_axis: str = "long"  # plate dimension the jaws close across: "long" (127.76 mm SBS) or "short" (85.48 mm)
    grip_gap_m: float = .128  # gap between the pads' inner faces on a held plate, within the bearing band (not the
    # narrowest point of the faces): each finger moves (grip_gap_m - bear_gap_m) / 2 along finger_axis
    open_gap_m: float = .140  # the same gap with the jaws open, to move onto or away from a plate (a station may
    # open less where the fingers would reach a tray, with its reason written there)
    grip_height_m: float = .050  # tool point above the plate bottom while held: pad_drop_m + PAD_SEAT_CLEARANCE_M
    tray_entry: str = "along"  # how the hand enters an instrument's plate tray: "along" its travel (from the
    # instrument side, the old file), "across" it (from the tray's side, clear of the front stop and the housing) or
    # "vertical" (straight down onto the opened tray from above)

    def __post_init__(self):
        if tuple(self.finger_axis) not in FINGER_AXES:
            raise ValueError(f"finger_axis {self.finger_axis!r} must be one of {', '.join(map(str, FINGER_AXES))} "
                             "(a unit axis of the finger frames' parent)")
        if self.tray_entry not in TRAY_ENTRIES:
            raise ValueError(f"tray_entry {self.tray_entry!r} must be one of {', '.join(TRAY_ENTRIES)}")


PROFILES = {
    "models/chemlab-assets/preciseflex_400.glb": Profile(
        root="pf400__root", lift="pf400__j1_z", shoulder="pf400__j2_shoulder", elbow="pf400__j3_elbow",
        wrist="pf400__j4_wrist", tool="pf400__tcp", fingers=("pf400__finger_left_frame", "pf400__finger_right_frame"),
        column=("pf400__column_frame",), coaxial=("pf400__shoulder_hub", "pf400__shoulder_ring"),
        gripper="pf400__gripper", pads=("pf400__finger_left", "pf400__finger_right"),
        lift_range_m=(-.140, .250),  # arm_motion.solve: shoulder axis 60 to 450 mm above the base, zero at 200 mm
        finger_gap_m=.116, pad_drop_m=.040, pad_height_m=.080, pad_bear_length_m=.095,  # pads 80 mm tall centred on the tool point, 116 mm apart at zero
        # Grip convention of the old file (simulator/arm_motion legacy): long side, 128 mm held, 140 mm open, tool
        # point 50 mm above the plate bottom, into a tray along its travel (the defaults)
        # The upper arm shell overlaps the column at every angle: at zero the shell reaches 52 mm behind the shoulder
        # axis and the column spine starts 14 mm behind it (38 mm overlap along x), the shell spans 241 to 306 mm and
        # the spine 40 to 668 mm in height. The model is being replaced (PyLabRobot PF400 modules).
        column_clearance=False),
}
# PyLabRobot PF400 modules (tools/build_pf400.py, panel/models/LICENSE-pylabrobot-pf400; from the simulation
# role). The root frame is Z up inside the file (pf400__root carries the Z-up to Y-up turn); at zero the shoulder axis
# is 77.6 mm above the base, links along +X (225 + 210 mm standard, 302 + 289 mm extended, tool 144 mm). The upper arm
# clears the column front by 10.4 to 10.5 mm over J2 +-80 deg (the simulation role's figure, to measure with
# tests/arm_clearance.py once the files are in). The file's zero is the bottom of the column's stroke (Brooks PF400
# manual Rev C p. 30, Rev D p. 32): the PyLabRobot driver's z = 0 puts the shoulder axis 77.57 mm above the base, the
# same point as pf400__j1_z = 0 in the files. Strokes of 400, 750 and 1160 mm: Rev C appendix B, Rev D pp. 32 and 69.
_PLR_PF400 = dict(
    root="pf400__root", lift="pf400__j1_z", shoulder="pf400__j2_shoulder", elbow="pf400__j3_elbow",
    wrist="pf400__j4_wrist", tool="pf400__tcp", fingers=("pf400__finger_left_frame", "pf400__finger_right_frame"),
    column=("pf400__column_frame",), coaxial=(),
    gripper="pf400__gripper", pads=("pf400__finger_left", "pf400__finger_right"),
    # J2 +-90 deg (the documented range is +-93 deg, Brooks PF400 product specification 612736). Measured on the five
    # files (triangle distance, tests/arm_clearance.py): upper arm 10.47 to 10.49 mm from the column within +-80 deg,
    # 10.50 mm at 90 deg, 10.42 mm at 91 deg, 9.14 mm at 92 deg and 7.78 to 7.85 mm at 93 deg, so +-90 deg keeps the
    # 10 mm column clearance by itself (the dispatcher's decision of 2026-11-25; the clearance check stays).
    j2_limit_rad=radians(90), up="z",
    # Pads 22.6 mm tall centred on the tool point (PyLabRobot s23 fingers, tool point 46 mm below the wrist), inner
    # faces 116 mm apart at zero, opening along the wrist frame's y like the old file. Measured by
    # tests/validate_arm_limits.py on the five files.
    # The s23 pads' inner faces are recessed: 116 mm apart at bumps 16 to 19 mm above the pads' lowest point (above a
    # held plate's top), 119.46 mm in the bearing band (the line role's C8 found it; measured by
    # tests/validate_arm_limits.py).
    finger_axis=(0, 1, 0), finger_gap_m=.116, bear_gap_m=.11946, pad_drop_m=.0113, pad_height_m=.0226,
    pad_bear_length_m=.016,  # two bearing segments of the s23 face, 16.0 mm together
    # Grip the plate's two long sides (85.48 mm across, portrait), tool axis along the plate's long axis, straight down
    # onto an opened tray: the 22.6 mm pads and the 144 mm tool cannot reach a CLARIOstar Plus tray along its travel
    # (housing 108 mm behind the plate centre, front stop 38 mm above the plate bottom). Draft convention of
    # 2026-11-25 (line role C8, simulation role C11 and this role verify it on the same reader): held gap 0.12 mm over
    # the plate side, open = the file's zero gap (both within the bearing band), tool point 21.3 mm above the plate bottom; the grasp point sits far enough
    # along the long axis that the gripper body passes the tray stop's end (per station, checked by mesh distance).
    # The datasheet allows both orientations: "Standard servo gripper can grip Life Science plates in both portrait
    # and landscape orientations" (Brooks PreciseFlex 400 Sample Handler, 379272-en-US Rev A 01/22, p. 2, Gripper).
    grip_axis="short", grip_gap_m=.0856, open_gap_m=.11946, grip_height_m=.0213, tray_entry="vertical")
_MODEL_ALIASES = {}
for _name, _stroke in (("pf400_standard", .400), ("pf400_extended", .400), ("pf400_z750", .750),
                       ("pf400_z1160", 1.160), ("pf400_ext_z1160", 1.160)):
    _model = f"models/{_name}.glb"
    _MODEL_ALIASES[f"models/pylabrobot-pf400/{_name}.glb"] = _model
    PROFILES[_model] = Profile(**_PLR_PF400, lift_range_m=(0.0, _stroke))
_AXES = {"x": (1, 2, 0), "y": (2, 0, 1), "z": (0, 1, 2)}  # (horizontal 1 = link direction at zero, horizontal 2, up)


def profile(model):
    """The Profile of a model path (as written in a manifest's part or a catalogue view)."""
    try:
        return PROFILES[_MODEL_ALIASES.get(model, model)]
    except KeyError:
        raise KeyError(f"no arm profile for {model}; add one to tools/pf400_limits.PROFILES") from None


def _wrap(angle):
    return (angle + pi) % (2 * pi) - pi


def _local(base, matrix, up="z"):
    """Origin of `matrix` in the frame `base` (4 x 4 row-major, rigid), as (along, across, up)."""
    offset = [matrix[r][3] - base[r][3] for r in range(3)]
    point = tuple(sum(base[r][c] * offset[r] for r in range(3)) for c in range(3))
    return tuple(point[i] for i in _AXES[up])


@lru_cache(maxsize=None)
def kinematics(model):
    """Sizes of an arm model at its file's zero, in metres: shoulder height above the base, upper arm, forearm and
    tool lengths (from the joint nodes' positions, not from meshes)."""
    from labdojo.paths import ROOT
    from labdojo.tools.assembly import glb_document, mat4_mul, trs_to_mat4

    model = _MODEL_ALIASES.get(model, model)
    arm = profile(model)
    doc = glb_document((ROOT / "panel" / model).resolve())
    nodes = doc["nodes"]
    parents = {child: index for index, node in enumerate(nodes) for child in node.get("children", [])}
    names = {node.get("name"): index for index, node in reversed(list(enumerate(nodes)))}

    def world(name):
        index, out = names[name], None
        while index is not None:
            node = nodes[index]
            if "matrix" in node:
                values = node["matrix"]
                local = [[values[c * 4 + r] for c in range(4)] for r in range(4)]
            else:
                local = trs_to_mat4(node.get("translation", (0, 0, 0)), node.get("rotation", (0, 0, 0, 1)),
                                    node.get("scale", (1, 1, 1)))
            out = local if out is None else mat4_mul(local, out)
            index = parents.get(index)
        return out

    base = world(arm.root)
    shoulder, elbow, wrist, tool = (_local(base, world(name), arm.up)
                                    for name in (arm.shoulder, arm.elbow, arm.wrist, arm.tool))
    length = lambda a, b: ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** .5  # noqa: E731
    return {"shoulder_height_m": shoulder[2], "upper_arm_m": length(shoulder, elbow), "forearm_m": length(elbow, wrist),
            "tool_m": length(wrist, tool)}


def joints(world, instance, model):
    """(lift m, J2, J3, J4 rad) of the arm instance `instance` of `model`; world(target) gives a 4 x 4 matrix."""
    arm = profile(model)
    base = world(f"{instance}:{arm.root}")
    shoulder, elbow, wrist, tool = (_local(base, world(f"{instance}:{name}"), arm.up)
                                    for name in (arm.shoulder, arm.elbow, arm.wrist, arm.tool))
    upper = atan2(elbow[1] - shoulder[1], elbow[0] - shoulder[0])
    fore = atan2(wrist[1] - elbow[1], wrist[0] - elbow[0])
    hand = atan2(tool[1] - wrist[1], tool[0] - wrist[0])
    return shoulder[2] - kinematics(model)["shoulder_height_m"], upper, _wrap(fore - upper), _wrap(hand - fore)


def violations(world, instance, model, label=""):
    """Messages for every joint limit the arm exceeds in this pose (empty when within all limits)."""
    arm = profile(model)
    lift, j2, j3, _ = joints(world, instance, model)
    out = []
    if abs(j2) > arm.j2_limit_rad + TOLERANCE_RAD:
        out.append(f"{label}{instance}: J2 {degrees(j2):.2f} deg beyond +-{degrees(arm.j2_limit_rad):.0f} deg")
    if abs(j3) > J3_LIMIT_RAD + TOLERANCE_RAD:
        out.append(f"{label}{instance}: J3 {degrees(j3):.2f} deg beyond +-{degrees(J3_LIMIT_RAD):.0f} deg")
    low, high = arm.lift_range_m
    if not low - TOLERANCE_M <= lift <= high + TOLERANCE_M:
        out.append(f"{label}{instance}: lift {lift * 1000:.1f} mm outside {low * 1000:.0f} to {high * 1000:.0f} mm "
                   "from the file's zero")
    return out
