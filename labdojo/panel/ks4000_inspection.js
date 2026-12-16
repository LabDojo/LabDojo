import { Box3, Quaternion, Vector3 } from "three";
import { Assembly } from "./assembly.js";

const SHAKER = "shaker";
const NEST = "nest";
const PLATE = "plate";
const HOOD = "ika_ks4000__hood";
const PLATFORM = "ika_ks4000__platform";
const ORBIT = "ika_ks4000__orbit_x";
const SEAT = "KS4000SbsSeat";
const PLATE_FRAME = "SBS96YUp";
const OPEN_ANGLE = -1.2;
const SEAT_HEIGHT_M = .2105;
const TRANSFER_LIFT_M = .04;
const TRANSFER_REACH_M = .42;
const ORBIT_RADIUS_M = .01;
const ORBIT_TURN_S = .8;

const OPEN = .4, OPENED = 1.6;
const LOAD_LIFT = 1.8, LOAD_REACH = 2.65, LOAD_LOWER = 4.05, SEATED = 4.7;
const CLOSE = 5.25, CLOSED = 6.45;
const START = 6.75, FULL_SPEED = 7.35, SLOW = 9.75, STOP = 10.35;
const REOPEN = 10.65, REOPENED = 11.85;
const UNLOAD_LIFT = 12.05, UNLOAD_REACH = 12.7, UNLOAD_LOWER = 14.1, UNLOADED = 14.95;
const RECLOSE = 15.1, RECLOSED = 16.3;
const DURATION = 17;

const PHASES = [
  [0, "待机"],
  [OPEN, "打开透明罩"],
  [LOAD_LIFT, "送入孔板"],
  [LOAD_LOWER, "孔板落座"],
  [CLOSE, "关闭透明罩"],
  [START, "启动摇台"],
  [FULL_SPEED, "水平振荡 · 20 mm"],
  [SLOW, "停稳归零"],
  [REOPEN, "打开透明罩"],
  [UNLOAD_LIFT, "取出孔板"],
  [RECLOSE, "关罩复位"],
  [DURATION, "演示完成"],
];

export function ks4000InspectionPhase(seconds) {
  return PHASES.findLast(([start]) => seconds >= start)?.[1] ?? PHASES[0][1];
}

function manifest(view) {
  const plateRotation = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), Math.PI / 2);
  const track = (instance, channel, keys, node) => ({ instance, channel, keys, node, interp: "smooth" });
  return {
    id: "ks4000_inspection",
    kind: "loop",
    period_s: DURATION,
    parts: {
      [SHAKER]: { type: "model", model: view.model, up_axis: "Z", license: "chemlab" },
      // The nest is already in the platform's original Z-up frame, as in the ring assembly.
      [NEST]: { type: "model", model: "models/ika_ks4000_sbs_nest.glb", up_axis: "Y", license: "project" },
      [PLATE]: { type: "model", model: "models/sbs96-standard.glb", up_axis: "Y", license: "project" },
    },
    instances: [
      { name: SHAKER, part: SHAKER },
      { name: NEST, part: NEST, parent: { instance: SHAKER, node: PLATFORM } },
      { name: PLATE, part: PLATE, parent: { instance: NEST, node: PLATE_FRAME } },
    ],
    inserts: [{
      instance: NEST, node: SEAT, where: "below", names: [PLATE_FRAME],
      rotations: { [PLATE_FRAME]: plateRotation.toArray() },
    }],
    hide: ["fixture_frame", ...Array.from({ length: 9 }, (_, i) => `sample_port_${i}`)]
      .map((name) => ({ instance: SHAKER, node: `ika_ks4000__${name}` })),
    tracks: [
      track(SHAKER, "rotate_x", [
        [0, 0], [OPEN, 0], [OPENED, OPEN_ANGLE], [CLOSE, OPEN_ANGLE], [CLOSED, 0],
        [REOPEN, 0], [REOPENED, OPEN_ANGLE], [RECLOSE, OPEN_ANGLE], [RECLOSED, 0],
      ], HOOD),
      track(PLATE, "translate_y", [
        [0, -SEAT_HEIGHT_M], [LOAD_LIFT, -SEAT_HEIGHT_M], [LOAD_REACH, TRANSFER_LIFT_M],
        [LOAD_LOWER, TRANSFER_LIFT_M], [SEATED, 0], [UNLOAD_LIFT, 0],
        [UNLOAD_REACH, TRANSFER_LIFT_M], [UNLOAD_LOWER, TRANSFER_LIFT_M], [UNLOADED, -SEAT_HEIGHT_M],
      ]),
      track(PLATE, "translate_z", [
        [0, TRANSFER_REACH_M], [LOAD_REACH, TRANSFER_REACH_M], [LOAD_LOWER, 0],
        [UNLOAD_REACH, 0], [UNLOAD_LOWER, TRANSFER_REACH_M],
      ]),
    ],
  };
}

class Ks4000Inspection extends Assembly {
  bind() {
    super.bind();
    this.orbit = this.resolve(SHAKER, ORBIT);
    this.orbitRest = this.orbit?.position.clone();
  }

  evaluate(seconds) {
    super.evaluate(seconds);
    if (!this.orbit) return;
    this.orbit.position.copy(this.orbitRest);
    const remainder = seconds % this.period;
    const time = remainder < 0 ? remainder + this.period : remainder;
    if (time <= START || time >= STOP) return;
    const ramp = Math.min(1, (time - START) / (FULL_SPEED - START), (STOP - time) / (STOP - SLOW));
    const radius = ORBIT_RADIUS_M * ramp * ramp * (3 - 2 * ramp);
    const phase = (time - FULL_SPEED) * 2 * Math.PI / ORBIT_TURN_S;
    // The GLB parent uses Z up. Its XY plane becomes the panel's horizontal XZ plane.
    this.orbit.position.x += radius * Math.cos(phase);
    this.orbit.position.y += radius * Math.sin(phase);
  }

  dynamicRoots() {
    const roots = super.dynamicRoots();
    return this.orbit ? Object.freeze([...roots, this.orbit]) : roots;
  }

  contactShadowRoots() {
    // The empty plate rests at floor height outside the shaker at both ends of the clip.
    // Only the fixed base tray and feet define the shaker's contact with the floor.
    return ["base_tray", "foot_0", "foot_1", "foot_2", "foot_3"]
      .map((part) => this.node(`${SHAKER}:ika_ks4000__${part}`)).filter(Boolean);
  }

  framingBounds() {
    // Frame both the moving hood and the plate's highest in/out poses from the start.
    const bounds = new Box3();
    for (const time of [0, LOAD_REACH, LOAD_LOWER, ...Array.from({ length: 12 }, (_, i) =>
      OPEN + (OPENED - OPEN) * (i + 1) / 12)]) {
      this.evaluate(time);
      bounds.expandByObject(this.root);
    }
    this.reset();
    return bounds;
  }
}

export function buildKs4000Inspection(loader, view) {
  return Ks4000Inspection.build(manifest(view), loader);
}
