import { Vector3 } from "three";

const SNAP_M = 1e-6;

// Measure the resting model in the PF400 root's XY plane, with Z as the lift axis.
export function createArmRetarget(root, { joints, tcp }, kinematics, mountYaw = 0) {
  const rootPosition = (node) => root.worldToLocal(node.getWorldPosition(new Vector3()));
  const [modelShoulder, modelElbow, modelWrist, modelTcp] = [...joints.slice(1), tcp].map(rootPosition);
  const horizontalDistance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  // GLB node translations are float32: a measurement within 1 um of the simulated length is that length,
  // so a model built for the simulation's geometry poses with the simulated joints unchanged.
  const snap = (measured, simulated) => (Math.abs(measured - simulated) <= SNAP_M ? simulated : measured);
  const sim = kinematics ?? {};
  const upper = snap(horizontalDistance(modelShoulder, modelElbow), sim.upper_m);
  const forearm = snap(horizontalDistance(modelElbow, modelWrist), sim.forearm_m);
  const tool = snap(horizontalDistance(modelWrist, modelTcp), sim.tool_m);
  const modelRestHeight = snap(modelTcp.z, sim.rest_tcp_height_m);
  const mountCos = Math.cos(mountYaw);
  const mountSin = Math.sin(mountYaw);
  // Keep the shoulder axis fixed even if the GLB origin is offset from it.
  const pivot = new Vector3(modelShoulder.x, modelShoulder.y, 0).multiply(root.scale);
  const pivotOffset = pivot.clone().applyQuaternion(root.quaternion);
  root.rotateZ(mountYaw);
  root.position.add(pivotOffset.sub(pivot.applyQuaternion(root.quaternion)));
  let warned = false;

  function solve([lift, shoulder, elbow, wrist]) {
    const { upper_m: simUpper, forearm_m: simForearm, tool_m: simTool, rest_tcp_height_m: restHeight } = kinematics;
    const forearmYaw = shoulder + elbow;
    const yaw = forearmYaw + wrist;
    // Forward kinematics of the simulated TCP, in the arm root's XY plane.
    const tcpX = simUpper * Math.cos(shoulder) + simForearm * Math.cos(forearmYaw) + simTool * Math.cos(yaw);
    const tcpY = simUpper * Math.sin(shoulder) + simForearm * Math.sin(forearmYaw) + simTool * Math.sin(yaw);
    const modelYaw = yaw - mountYaw;
    const x = mountCos * tcpX + mountSin * tcpY - tool * Math.cos(modelYaw);
    const y = -mountSin * tcpX + mountCos * tcpY - tool * Math.sin(modelYaw);
    const cosElbow = (x * x + y * y - upper * upper - forearm * forearm) / (2 * upper * forearm);
    if (!Number.isFinite(cosElbow) || Math.abs(cosElbow) > 1 + 1e-9) return null;
    const solvedElbow = (elbow < 0 ? -1 : 1) * Math.acos(Math.max(-1, Math.min(1, cosElbow)));
    const angle = Math.atan2(y, x) - Math.atan2(forearm * Math.sin(solvedElbow), upper + forearm * Math.cos(solvedElbow));
    const turn = 2 * Math.PI;
    const solvedShoulder = angle - turn * Math.round(angle / turn);
    return [lift + restHeight - modelRestHeight, solvedShoulder, solvedElbow, modelYaw - solvedShoulder - solvedElbow];
  }

  return {
    // Null tells the caller to leave the previous joint and gripper positions in place.
    pose(joints) {
      const modelJoints = kinematics ? solve(joints) : null;
      if (!modelJoints && !warned) {
        console.warn("Unable to retarget the PF400 pose. Keeping the last arm pose.");
        warned = true;
      }
      return modelJoints;
    },
  };
}
