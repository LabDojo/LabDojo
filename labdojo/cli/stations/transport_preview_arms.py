"""Named opt-in pose controls for virtual display arms. No gripper or payload is modelled."""

from dataclasses import dataclass

from labdojo.paths import ROOT
from labdojo.simulator import transport_devices
from labdojo.simulator.device_commands import arg
from labdojo.simulator.run_workcell import load_toml

from . import register
from .common import Station, StationAction, reject


# Degrees relative to each asset's own source reference, not hardware homing coordinates.
# X5: the pinned RoboDojo GLB asset.extras.displayJointOffsetsDeg, in axis order.
# xArm 6: the existing transport_assets.toml panel inspection sequence, in joint order.
INSPECTION_OFFSETS_DEG = {
    "arx_x5": (0.0, 68.0, 105.0, -31.0, 0.0, 0.0),
    "ufactory_xarm6": (25.0, 15.0, -45.0, 5.0, 30.0, 25.0),
}
REFERENCE_OFFSETS_DEG = (0.0,) * 6
POSES = ("rest", "inspection")
MOVE = "move_preview_pose"


@dataclass
class PreviewArm:
    asset: str
    preview_pose: str = "rest"


def _offsets(asset, pose):
    return list(INSPECTION_OFFSETS_DEG[asset] if pose == "inspection" else REFERENCE_OFFSETS_DEG)


def _manual(asset):
    preview = transport_devices.cli_manual(asset)
    return {
        "purpose": "Switch the unloaded virtual arm between its source reference and inspection poses.",
        "principle": (preview["principle"] + " The CLI sets discrete preview joint offsets. "
                      "It does not model a trajectory, plate handling, or hardware control."),
    }


def _xarm_catalog():
    entry = load_toml(ROOT / "transport_assets.toml")["instruments"]["ufactory_xarm6"]
    return entry | {"manual": transport_devices.cli_manual("ufactory_xarm6")}


def _setup(session, device):
    asset = session.workcell.devices[device]["asset"]
    # The base ARX catalogue entry has no conventional manual, so seed the same
    # fallback as its read-only station. The instance-specific guide uses _manual.
    session.catalog[asset].setdefault("manual", transport_devices.cli_manual(asset))
    return PreviewArm(asset)


def _public_state(arm):
    return {
        "state": "idle",
        "display_only": True,
        "preview_pose": arm.preview_pose,
        "joint_offsets_deg": _offsets(arm.asset, arm.preview_pose),
    }


def _arguments(_device, _parameters, _plate):
    return {"pose": arg("string", "unloaded virtual reference or inspection pose", enum=POSES)}


def _require(view, values, _checks):
    if view["state"]["preview_pose"] == values["pose"]:
        reject("CommandRejected", "The virtual arm is already at this preview pose.",
               "use read to inspect the current pose or select the other supported pose")


def _apply(session, device, values):
    arm = session.station_object(device)
    arm.preview_pose = values["pose"]
    return {"preview_pose": arm.preview_pose, "joint_offsets_deg": _offsets(arm.asset, arm.preview_pose)}


def _project(view, values, _checks):
    view["state"]["preview_pose"] = values["pose"]
    view["state"]["joint_offsets_deg"] = _offsets(view["asset"], values["pose"])


for asset in INSPECTION_OFFSETS_DEG:
    register(Station(
        asset,
        actions={MOVE: StationAction(
            name=MOVE,
            description="Set this simulated unloaded arm to a named preview pose.",
            synchronous=True,
            arguments=_arguments,
            needs_plate=False,
            require=_require,
            apply=_apply,
            project=_project,
            preconditions="choose a supported pose different from the current virtual pose",
            returns={
                "preview_pose": {"description": "current virtual pose"},
                "joint_offsets_deg": {"description": "six offsets relative to the source reference", "unit": "deg"},
            },
        )},
        settings=(),
        manual=lambda _catalog, asset=asset: _manual(asset),
        setup=_setup,
        recoverable=False,
        catalog_entry=_xarm_catalog if asset == "ufactory_xarm6" else None,
        public_state=_public_state,
        layout_opt_in=True,
        instance_actions=(MOVE,),
        instance_state_fields=("display_only", "preview_pose", "joint_offsets_deg"),
    ), mode="preview_pose")
