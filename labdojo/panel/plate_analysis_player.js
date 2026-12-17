// Dynamic mechanical replay player for the static homepage `plate_analysis_cell` assembly.
// Drives 4 PF400 arms, 8 stations (Tier 1 access, Tier 2 process, Tier 3 fault_locked), and twin-lane maglev movers.
import {
  BoxGeometry,
  Color,
  Group,
  Matrix4,
  Mesh,
  MeshStandardMaterial,
  Quaternion,
  Vector3,
} from "three";
import { clamp01, evaluateMechanicalState, smoothstep } from "./mechanical_replay.js";
import { loadSbs96Plate, makeSbs96Plate } from "./sbs96_plate.js";

const DEFAULT_CARRIER_MOVERS = Object.freeze({
  P1: "mover_5",
  P2: "mover_6",
  "dye-plate-01": "mover_5",
});

const CARRIER_COLORS = Object.freeze({
  P1: 0x365bb0,
  P2: 0x117764,
  "dye-plate-01": 0x365bb0,
});

const MOVER_HEIGHT_Y_M = 0.194;
const MOVER_SEAT_OFFSET_Y_M = 0.012;
const RETAINED_DYNAMIC_INSERTS = new Set(["centrifuge:pose_rotor_spin"]);
const JOINT_Z_AXIS = new Vector3(0, 0, 1);
const _tmpVec = new Vector3();
const _tmpAxis = new Vector3();
const _tmpQuat = new Quaternion();
const _tmpMat = new Matrix4();
const _invMat = new Matrix4();
const _yAxis = new Vector3(0, 1, 0);

const PA_DUMMY_EXACT_NAMES = Object.freeze({
  absorbance_reader: Object.freeze(["bmg_clariostarplus__microplate", "bmg_clariostarplus__microplate_wells"]),
  incubated_shaker: Object.freeze([
    "ika_ks4000__fixture_frame",
    "ika_ks4000__sample_port_0",
    "ika_ks4000__sample_port_1",
    "ika_ks4000__sample_port_2",
    "ika_ks4000__sample_port_3",
    "ika_ks4000__sample_port_4",
    "ika_ks4000__sample_port_5",
    "ika_ks4000__sample_port_6",
    "ika_ks4000__sample_port_7",
    "ika_ks4000__sample_port_8",
  ]),
  plate_peeler: Object.freeze(["PreviewLabware", "InspectionPlate"]),
  plate_sealer: Object.freeze(["ahs__sample_frame"]),
  plate_shaker: Object.freeze(["InspectionPlate"]),
});

function normalizeAngleRad(angle) {
  let a = Number(angle || 0);
  while (a > Math.PI) a -= Math.PI * 2;
  while (a <= -Math.PI) a += Math.PI * 2;
  return a;
}

function collectPaDummyNodes(aid, group) {
  if (!group) return [];
  const exact = new Set(PA_DUMMY_EXACT_NAMES[aid] || []);
  const nodes = [];
  const seen = new Set();
  group.traverse((obj) => {
    const nm = obj?.name || "";
    if (!nm || seen.has(obj)) return;
    const isSealerExtra = aid === "plate_sealer" && nm.startsWith("ahs__external_plate__");
    if (exact.has(nm) || isSealerExtra) {
      seen.add(obj);
      nodes.push(obj);
    }
  });
  return nodes;
}

function isObjectTreeVisible(obj) {
  for (let cur = obj; cur; cur = cur.parent) {
    if (!cur.visible) return false;
  }
  return true;
}

let kinematicsCachePromise = null;

function round4(value) {
  return Math.round(Number(value) * 1e4) / 1e4;
}

function roundVec3(v) {
  return [round4(v.x), round4(v.y), round4(v.z)];
}

async function fetchKinematicsSpec(explicitUrl = null) {
  if (explicitUrl) {
    const resp = await fetch(explicitUrl);
    if (!resp.ok) throw new Error(`Failed to fetch kinematics spec (${resp.status}): ${explicitUrl}`);
    return resp.json();
  }
  if (!kinematicsCachePromise) {
    const urls = [];
    if (typeof import.meta?.url === "string") {
      urls.push(new URL("./models/workcells/plate_analysis_cell/plate_analysis_kinematics.json", import.meta.url).href);
    }
    urls.push("./models/workcells/plate_analysis_cell/plate_analysis_kinematics.json",
      "./assets/workcell-3d/panel/models/workcells/plate_analysis_cell/plate_analysis_kinematics.json",
      "./plate_analysis_kinematics.json", "./assets/workcell-3d/panel/plate_analysis_kinematics.json");
    kinematicsCachePromise = (async () => {
      let lastErr = null;
      for (const url of urls) {
        try {
          const resp = await fetch(url);
          if (resp.ok) return await resp.json();
        } catch (err) {
          lastErr = err;
        }
      }
      kinematicsCachePromise = null;
      throw lastErr || new Error("Unable to load plate_analysis_kinematics.json");
    })();
  }
  return kinematicsCachePromise;
}

function sampleTrajectoryPose(traj, frac) {
  const kfs = traj?.keyframes || [];
  if (!kfs.length) return { j1_z_m: 0.34, j2_rad: 0, j3_rad: 0, j4_rad: 0, finger_m: 0 };
  const t = clamp01(frac);
  if (t <= kfs[0].t) return kfs[0];
  const last = kfs[kfs.length - 1];
  if (t >= last.t) return last;
  for (let i = 0; i < kfs.length - 1; i++) {
    const a = kfs[i];
    const b = kfs[i + 1];
    if (t >= a.t && t <= b.t) {
      const span = b.t - a.t;
      const u = span > 1e-9 ? clamp01((t - a.t) / span) : 0;
      const s = smoothstep(u);
      return {
        j1_z_m: a.j1_z_m + (b.j1_z_m - a.j1_z_m) * s,
        j2_rad: a.j2_rad + (b.j2_rad - a.j2_rad) * s,
        j3_rad: a.j3_rad + (b.j3_rad - a.j3_rad) * s,
        j4_rad: a.j4_rad + (b.j4_rad - a.j4_rad) * s,
        finger_m: a.finger_m + (b.finger_m - a.finger_m) * s,
      };
    }
  }
  return last;
}

function sampleScalarKeyframes(keyframes, tau) {
  if (!Array.isArray(keyframes) || !keyframes.length) return 0;
  const x = clamp01(tau);
  if (x <= keyframes[0][1]) return Number(keyframes[0][0]);
  const last = keyframes[keyframes.length - 1];
  if (x >= last[1]) return Number(last[0]);
  for (let i = 0; i < keyframes.length - 1; i++) {
    const [v0, t0] = keyframes[i];
    const [v1, t1] = keyframes[i + 1];
    if (x >= t0 && x <= t1) {
      const span = Number(t1) - Number(t0);
      const u = span > 1e-9 ? clamp01((x - Number(t0)) / span) : 0;
      return Number(v0) + (Number(v1) - Number(v0)) * u;
    }
  }
  return Number(last[0]);
}

function sampleTilePathXZ(tileNames, tileMap, u) {
  if (!Array.isArray(tileNames) || !tileNames.length) return null;
  const pts = tileNames.map((id) => tileMap?.[id]?.position_m).filter(Boolean);
  if (!pts.length) return null;
  if (pts.length === 1) return [Number(pts[0][0]), Number(pts[0][2])];
  const f = clamp01(u) * (pts.length - 1);
  const idx = Math.min(pts.length - 2, Math.floor(f));
  const seg = f - idx;
  const a = pts[idx];
  const b = pts[idx + 1];
  return [
    Number(a[0]) + (Number(b[0]) - Number(a[0])) * seg,
    Number(a[2]) + (Number(b[2]) - Number(a[2])) * seg,
  ];
}

function setNodeOffset(info, channel, axisArr, value) {
  const { node, restPos, restQuat } = info;
  if (!node) return;
  if (channel === "translate") {
    _tmpAxis.set(Number(axisArr[0]), Number(axisArr[1]), Number(axisArr[2]));
    node.position.copy(restPos).addScaledVector(_tmpAxis, value);
  } else if (channel === "rotate") {
    _tmpAxis.set(Number(axisArr[0]), Number(axisArr[1]), Number(axisArr[2])).normalize();
    _tmpQuat.setFromAxisAngle(_tmpAxis, value);
    node.quaternion.copy(restQuat).multiply(_tmpQuat);
  } else if (channel === "visibility") {
    node.visible = value >= 0.5;
  }
}

function resolveColorHex(carrierId) {
  if (CARRIER_COLORS[carrierId]) return CARRIER_COLORS[carrierId];
  return carrierId === "P2" ? 0x117764 : 0x365bb0;
}

export class PlateAnalysisPlayer {
  /** Create a runtime player instance for plate_analysis_cell replays. */
  constructor({ kinematics = null, kinematicsUrl = null } = {}) {
    this._kinematicsOverride = kinematics;
    this._kinematicsUrl = kinematicsUrl;
    this.kinematics = null;
    this.scene = null;
    this.assembly = null;
    this.run = null;
    this.overlayRoot = null;
    this.onResetWide = null;
    this.bound = false;
    this.disposed = false;

    this._savedInserts = [];
    this._savedMovers = [];
    this._savedOnboards = [];
    this._savedDummies = [];
    this._arms = new Map();
    this._stations = new Map();
    this._movers = new Map();
    this._plates = new Map();
    this._tcpAnchors = new Map();
    this._carrierMovers = { ...DEFAULT_CARRIER_MOVERS };

    this._camBar = null;
    this._camButtons = [];
    this._camMode = "wide";
    this._controlsStartHandler = null;
    this._plateTemplate = null;
    this._lastState = null;
    this._lastStep = null;
    this._lastPhase = 0;
    this._lastTSec = 0;
    this._zh = false;
    this._followTarget = new Vector3();
    this._followDir = new Vector3(-1.05, 1.9, 0.64).normalize();
  }

  /** Bind the player onto a loaded Scene with assembly.manifest.id === 'plate_analysis_cell'. */
  async bind(scene, run, { overlayRoot = null, onResetWide = null, zh = false } = {}) {
    if (!scene?.assembly || scene.assembly.manifest?.id !== "plate_analysis_cell") {
      throw new Error("PlateAnalysisPlayer requires an active plate_analysis_cell assembly");
    }
    this.dispose();
    this.disposed = false;
    this.scene = scene;
    this.assembly = scene.assembly;
    this.run = run;
    this.overlayRoot = overlayRoot;
    this.onResetWide = onResetWide;
    this._zh = Boolean(zh);

    this.kinematics = this._kinematicsOverride || (await fetchKinematicsSpec(this._kinematicsUrl));
    if (this.disposed || this.scene?.assembly !== this.assembly) return this;

    const plateLoader = this.scene.loader || this.scene.gltfLoader || this.scene._gltfLoader || null;
    if (plateLoader) {
      this._plateTemplate = await loadSbs96Plate(plateLoader);
    }
    if (this.disposed || this.scene?.assembly !== this.assembly) return this;

    this._carrierMovers = {
      ...DEFAULT_CARRIER_MOVERS,
      ...(run?.plate_analysis_mechanics?.carrier_movers || {}),
    };

    this._cacheAndResetInserts();
    this._setupMoversAndOnboards();
    this._setupArms();
    this._setupStations();
    this._setupPlates();
    this._calibrateTcpAnchors();
    this._setupCameraBar();

    this.bound = true;
    globalThis.__labdojoPlateAnalysisDebug = {
      player: this,
      getSnapshot: () => this.getSnapshot(),
      setPhase: (phase) => {
        if (this._lastStep) this.evaluateAt(this.run, this._lastStep, phase);
        return this.getSnapshot();
      },
    };

    const firstStep = run?.steps?.[0] || null;
    if (firstStep) {
      this.evaluateAt(run, firstStep, 1);
    }
    return this;
  }

  _cacheAndResetInserts() {
    this._savedInserts = [];
    for (const ins of this.kinematics?.static_pose_inserts || []) {
      const node =
        this.assembly.node({ instance: ins.instance, node: ins.insert_node }) ||
        this.assembly.node({ instance: ins.instance, node: ins.target_node });
      if (!node) continue;
      this._savedInserts.push({
        node,
        pos: node.position.clone(),
        quat: node.quaternion.clone(),
      });
      const key = `${ins.instance}:${ins.insert_node}`;
      if (ins.reset_on_dynamic_bind && !RETAINED_DYNAMIC_INSERTS.has(key)) {
        const t = ins.dynamic_rest_translation_m || [0, 0, 0];
        const q = ins.dynamic_rest_rotation_quat || [0, 0, 0, 1];
        node.position.set(Number(t[0]), Number(t[1]), Number(t[2]));
        node.quaternion.set(Number(q[0]), Number(q[1]), Number(q[2]), Number(q[3])).normalize();
      }
    }
  }

  _setupMoversAndOnboards() {
    this._savedMovers = [];
    this._savedOnboards = [];
    this._movers.clear();

    const activeMoverNames = new Set(Object.values(this._carrierMovers));
    for (const inst of this.assembly.manifest.instances || []) {
      if (inst.part === "mover") {
        const grp = this.assembly.node(inst.name);
        if (!grp) continue;
        this._savedMovers.push({ group: grp, visible: grp.visible, pos: grp.position.clone() });
        const keep = activeMoverNames.has(inst.name);
        grp.visible = keep;
        if (keep) {
          const seatSlot = new Group();
          seatSlot.name = `${inst.name}_runtime_seat`;
          seatSlot.position.set(0, MOVER_SEAT_OFFSET_Y_M, 0);
          grp.add(seatSlot);
          this._movers.set(inst.name, { id: inst.name, group: grp, seatSlot, active: false, u: 0, carrierId: null });
        }
      } else if (inst.part === "onboard") {
        const grp = this.assembly.node(inst.name);
        if (!grp) continue;
        this._savedOnboards.push({ group: grp, visible: grp.visible });
        grp.visible = false;
      }
    }
  }

  // Each plate has a dedicated mover. While the arm or device owns the
  // plate, the empty mover remains at the handoff dock. Rebuild that dock
  // from this step even when seeking straight past an entire leg.
  _parkedTiles(initialMounts, events, tSec) {
    const tiles = new Map();
    for (const [cid, mount] of Object.entries(initialMounts || {})) {
      const [kind, id] = mount.split(":");
      const tile = kind === "station" ? this.kinematics.stations[id]?.dock_id : kind === "dock" ? id : null;
      if (tile) tiles.set(this._carrierMovers[cid], tile);
    }
    for (const ev of events) {
      if (ev.kind === "mover_leg" && ev.t_end_s <= tSec) tiles.set(ev.mover_id, ev.dst_dock);
    }
    return tiles;
  }

  _setupArms() {
    this._arms.clear();
    for (const [armId, spec] of Object.entries(this.kinematics?.arms || {})) {
      const group = this.assembly.node(armId);
      const j1 = this.assembly.node({ instance: armId, node: "pf400__j1_z" });
      const j2 = this.assembly.node({ instance: armId, node: "pf400__j2_shoulder" });
      const j3 = this.assembly.node({ instance: armId, node: "pf400__j3_elbow" });
      const j4 = this.assembly.node({ instance: armId, node: "pf400__j4_wrist" });
      const fingerL = this.assembly.node({ instance: armId, node: "pf400__finger_left" });
      const fingerR = this.assembly.node({ instance: armId, node: "pf400__finger_right" });
      const tcp = this.assembly.node({ instance: armId, node: "pf400__tcp" });

      const saveNode = (node) => (node ? { node, pos: node.position.clone(), quat: node.quaternion.clone() } : null);
      const tcpSlot = new Group();
      tcpSlot.name = `${armId}_tcp_plate_slot`;
      if (tcp) tcp.add(tcpSlot);

      const rec = {
        armId,
        spec,
        group,
        j1: saveNode(j1),
        j2: saveNode(j2),
        j3: saveNode(j3),
        j4: saveNode(j4),
        fingerL: saveNode(fingerL),
        fingerR: saveNode(fingerR),
        tcp,
        tcpSlot,
        home: spec.home || { j1_z_m: 0.34, j2_rad: 0, j3_rad: 0, j4_rad: 0, finger_m: 0 },
        currentPose: { ...(spec.home || {}) },
        active: false,
        u: 0,
        carrying: false,
        carrierId: null,
        trajectoryRef: null,
      };
      this._arms.set(armId, rec);
      this._applyArmPose(rec, rec.home);
    }
  }

  _applyArmPose(armRec, pose) {
    if (!armRec || !pose) return;
    if (armRec.j1) {
      armRec.j1.node.position.copy(armRec.j1.pos);
      armRec.j1.node.position.z += Number(pose.j1_z_m ?? 0);
    }
    if (armRec.j2) {
      _tmpQuat.setFromAxisAngle(JOINT_Z_AXIS, Number(pose.j2_rad ?? 0));
      armRec.j2.node.quaternion.copy(armRec.j2.quat).multiply(_tmpQuat);
    }
    if (armRec.j3) {
      _tmpQuat.setFromAxisAngle(JOINT_Z_AXIS, Number(pose.j3_rad ?? 0));
      armRec.j3.node.quaternion.copy(armRec.j3.quat).multiply(_tmpQuat);
    }
    if (armRec.j4) {
      _tmpQuat.setFromAxisAngle(JOINT_Z_AXIS, Number(pose.j4_rad ?? 0));
      armRec.j4.node.quaternion.copy(armRec.j4.quat).multiply(_tmpQuat);
    }
    const f = Number(pose.finger_m ?? 0);
    if (armRec.fingerL) {
      armRec.fingerL.node.position.copy(armRec.fingerL.pos);
      armRec.fingerL.node.position.x += f;
    }
    if (armRec.fingerR) {
      armRec.fingerR.node.position.copy(armRec.fingerR.pos);
      armRec.fingerR.node.position.x -= f;
    }
    armRec.currentPose = {
      j1_z_m: round4(pose.j1_z_m ?? 0),
      j2_rad: round4(pose.j2_rad ?? 0),
      j3_rad: round4(pose.j3_rad ?? 0),
      j4_rad: round4(pose.j4_rad ?? 0),
      finger_m: round4(f),
    };
  }

  _setupStations() {
    this._stations.clear();
    this._savedDummies = [];
    const { root } = this.assembly;
    for (const [aid, stSpec] of Object.entries(this.kinematics?.stations || {})) {
      const group = this.assembly.node(stSpec.instance || aid);
      if (!group) continue;
      const dummyNodes = collectPaDummyNodes(aid, group);
      for (const dNode of dummyNodes) {
        this._savedDummies.push({ node: dNode, visible: dNode.visible });
        dNode.visible = false;
      }
      const restNodes = new Map();
      const cacheMotionNode = (m) => {
        if (!m?.node || restNodes.has(m.node)) return;
        const node = this.assembly.node({ instance: stSpec.instance || aid, node: m.node });
        if (!node) return;
        restNodes.set(m.node, {
          node,
          restPos: node.position.clone(),
          restQuat: node.quaternion.clone(),
          restVisible: node.visible,
        });
      };
      for (const m of stSpec.access_motions || []) cacheMotionNode(m);
      for (const m of stSpec.process_motions || []) cacheMotionNode(m);

      // Move station to exact open pose once to compute flush seatAnchor inside seat_parent_node.
      for (const m of stSpec.access_motions || []) {
        const info = restNodes.get(m.node);
        if (info) setNodeOffset(info, m.channel, m.axis, Number(m.open ?? 0));
      }
      root.updateMatrixWorld(true);

      const seatParentNode = this.assembly.node({
        instance: stSpec.instance || aid,
        node: stSpec.seat_parent_node,
      }) || group;
      const seatAnchor = new Group();
      seatAnchor.name = `seat_${aid}`;
      const seatWorld = stSpec.seat_open_world_m || stSpec.position_m || [0, 0.2, -2.2];
      const yawRad = (Number(stSpec.plate_yaw_deg ?? 0) * Math.PI) / 180;
      const desiredQuat = new Quaternion().setFromAxisAngle(_yAxis, yawRad);
      const desiredWorldMat = new Matrix4().compose(
        new Vector3(Number(seatWorld[0]), Number(seatWorld[1]), Number(seatWorld[2])),
        desiredQuat,
        new Vector3(1, 1, 1),
      );
      _invMat.copy(seatParentNode.matrixWorld).invert().multiply(desiredWorldMat);
      _invMat.decompose(seatAnchor.position, seatAnchor.quaternion, _tmpVec);
      seatParentNode.add(seatAnchor);

      let faultLed = null;
      if (aid === "centrifuge") {
        const mat = new MeshStandardMaterial({
          color: 0xff2b2b,
          emissive: new Color(0xff1e1e),
          emissiveIntensity: 3.0,
          roughness: 0.25,
        });
        faultLed = new Mesh(new BoxGeometry(0.34, 0.022, 0.018), mat);
        faultLed.name = "centrifuge_fault_lock_led";
        faultLed.position.set(0, 0.342, 0.346);
        faultLed.visible = false;
        group.add(faultLed);
      }

      const stRec = {
        asset: aid,
        spec: stSpec,
        group,
        restNodes,
        dummyNodes,
        seatParentNode,
        seatAnchor,
        faultLed,
        open: 0,
        state: "idle",
        faultLocked: false,
        carrierId: null,
      };
      this._resetStationPose(stRec);
      this._stations.set(aid, stRec);
    }
  }

  _resetStationPose(stRec) {
    for (const info of stRec.restNodes.values()) {
      info.node.position.copy(info.restPos);
      info.node.quaternion.copy(info.restQuat);
      info.node.visible = info.restVisible;
    }
    for (const dNode of stRec.dummyNodes || []) {
      if (dNode) dNode.visible = false;
    }
    if (stRec.faultLed) stRec.faultLed.visible = false;
  }

  _applyStationState(stRec, dstate, stepPhase) {
    this._resetStationPose(stRec);
    const locked = Boolean(dstate?.fault_locked || dstate?.state === "fault_locked");
    const openFrac = locked ? 0.0 : clamp01(Number(dstate?.open ?? 0));
    const state = dstate?.state || "idle";

    for (const m of stRec.spec.access_motions || []) {
      const info = stRec.restNodes.get(m.node);
      if (!info) continue;
      const val = Number(m.rest ?? 0) + (Number(m.open ?? 0) - Number(m.rest ?? 0)) * openFrac;
      setNodeOffset(info, m.channel, m.axis, val);
    }

    if (state === "processing" && !locked) {
      const procMotions = stRec.spec.process_motions || [];
      const p = clamp01(stepPhase);
      const isOrbital = stRec.asset === "incubated_shaker" || stRec.asset === "plate_shaker";
      const cyc = isOrbital ? (p * 4) % 1 : p;
      const env = isOrbital ? (p <= 0 || p >= 1 ? 0 : Math.min(1, p / 0.08, (1 - p) / 0.08)) : 1;
      for (const m of procMotions) {
        const info = stRec.restNodes.get(m.node);
        if (!info) continue;
        const sampled = sampleScalarKeyframes(m.keyframes, cyc);
        const restVal = Number(m.rest ?? 0);
        const delta = m.channel === "visibility" ? sampled : (sampled - restVal) * env;
        setNodeOffset(info, m.channel, m.axis, delta);
      }
    }

    if (stRec.faultLed) stRec.faultLed.visible = state === "fault_locked" && locked;
    stRec.open = round4(openFrac);
    stRec.state = state;
    stRec.faultLocked = locked;
    stRec.carrierId = dstate?.carrier_id || null;
  }

  _setupPlates() {
    this._plates.clear();
    const cids = new Set(Object.keys(this.run?.plate_analysis_mechanics?.carrier_movers || {}));
    for (const s of this.run?.steps || []) {
      if (s.plate_id) cids.add(s.plate_id);
      for (const cid of Object.keys(s.plates || {})) cids.add(cid);
    }
    if (!cids.size) cids.add("P1");
    for (const cid of cids) {
      let mesh;
      if (this._plateTemplate) {
        mesh = makeSbs96Plate(this._plateTemplate, { color: resolveColorHex(cid) });
      } else {
        mesh = new Mesh(
          new BoxGeometry(0.12776, 0.0144, 0.08548).translate(0, 0.0072, 0),
          new MeshStandardMaterial({ color: resolveColorHex(cid), roughness: 0.45 }),
        );
      }
      mesh.name = `runtime_plate_${cid}`;
      mesh.visible = false;
      this._plates.set(cid, {
        carrierId: cid,
        mesh,
        mount: null,
        parentName: null,
        parentNode: null,
      });
    }
  }

  _calibrateTcpAnchors() {
    this._tcpAnchors.clear();
    const { root } = this.assembly;
    for (const [tRef, traj] of Object.entries(this.kinematics?.arm_trajectories || {})) {
      const armRec = this._arms.get(traj.arm_id);
      const st = this.kinematics?.stations?.[traj.station_id];
      if (!armRec?.tcp || !st) continue;
      const stationFrac = traj.direction === "load" ? Number(traj.release_frac ?? 0.7) : Number(traj.grasp_frac ?? 0.3);
      const pose = sampleTrajectoryPose(traj, stationFrac);
      this._applyArmPose(armRec, pose);
      root.updateMatrixWorld(true);

      const seatWorld = st.seat_open_world_m;
      const yawRad = (Number(st.plate_yaw_deg ?? 0) * Math.PI) / 180;
      const desiredWorldMat = new Matrix4().compose(
        new Vector3(Number(seatWorld[0]), Number(seatWorld[1]), Number(seatWorld[2])),
        new Quaternion().setFromAxisAngle(_yAxis, yawRad),
        new Vector3(1, 1, 1),
      );
      _invMat.copy(armRec.tcp.matrixWorld).invert().multiply(desiredWorldMat);
      const pos = new Vector3();
      const quat = new Quaternion();
      _invMat.decompose(pos, quat, _tmpVec);
      this._tcpAnchors.set(tRef, { pos, quat });
    }
    // Restore all arms back to home pose after calibration.
    for (const armRec of this._arms.values()) this._applyArmPose(armRec, armRec.home);
    root.updateMatrixWorld(true);
  }

  _setupCameraBar() {
    if (!this.overlayRoot) return;
    const bar = document.createElement("div");
    bar.className = "rs-l5-cam-bar rs-plate-cameras";
    bar.setAttribute("role", "group");
    const modes = ["wide", "follow"];
    const buttons = modes.map((mode) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rs-l5-cam-btn";
      btn.dataset.plateCamera = mode;
      btn.addEventListener("click", () => this.setCameraPreset(mode));
      bar.append(btn);
      return btn;
    });
    this.overlayRoot.append(bar);
    this._camBar = bar;
    this._camButtons = buttons;
    this._controlsStartHandler = () => this._markCameraMode("manual");
    this.scene?.controls?.addEventListener("start", this._controlsStartHandler);
    this._markCameraMode(this.scene?.isDefaultView?.() ? "wide" : "manual");
    this.setLang(this._zh);
  }

  _markCameraMode(next) {
    this._camMode = next;
    for (const btn of this._camButtons) {
      const active = btn.dataset.plateCamera === next;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
  }

  /** Toggle camera label localization (zh vs en). */
  setLang(zh) {
    this._zh = Boolean(zh);
    if (!this._camBar || this._camButtons.length < 2) return;
    this._camBar.setAttribute("aria-label", this._zh ? "工位镜头" : "Workcell camera");
    this._camButtons[0].textContent = this._zh ? "全线" : "Full line";
    this._camButtons[1].textContent = this._zh ? "跟随作业" : "Follow work";
  }

  /** Switch camera preset ('wide' or 'follow') without overriding manual user orbit during replay ticks. */
  setCameraPreset(mode) {
    const targetMode = mode === "follow" ? "follow" : "wide";
    this._markCameraMode(targetMode);
    if (targetMode === "wide") {
      this.onResetWide?.();
    } else {
      this._applyFollowCamera();
    }
    this.scene?.drawSoon?.();
  }

  _applyFollowCamera() {
    if (this._camMode !== "follow" || !this.scene?.camera || !this.scene?.controls || !this._lastState) return;
    const focus = new Vector3();
    let found = false;
    for (const armRec of this._arms.values()) {
      if (armRec.active && armRec.tcp) {
        armRec.tcp.getWorldPosition(focus);
        found = true;
        break;
      }
    }
    if (!found) {
      for (const mRec of this._movers.values()) {
        if (mRec.active) {
          mRec.group.getWorldPosition(focus);
          found = true;
          break;
        }
      }
    }
    if (!found) {
      for (const stRec of this._stations.values()) {
        if (stRec.faultLocked || stRec.state === "processing" || stRec.open > 0.01) {
          stRec.seatAnchor.getWorldPosition(focus);
          found = true;
          break;
        }
      }
    }
    if (!found) return;
    const { camera, controls } = this.scene;
    controls.target.copy(focus);
    const span = Math.max(1.05, 1.75 / Math.max(0.6, camera.aspect || 1.6));
    const dist = span / (2 * Math.tan((camera.fov * Math.PI) / 360));
    camera.position.copy(focus).addScaledVector(this._followDir, dist);
    controls.update();
  }

  /** Step shortcut alias matching player interface. */
  setStep(run, step, phase = 1) {
    this.evaluateAt(run, step, phase);
  }

  /** Evaluate full 3D scene state for a step and intra-step phase in [0, 1]. */
  evaluateAt(run, step, phase = 1) {
    if (!this.bound || !this.assembly || !step) return;
    const p = clamp01(phase);
    const activeRun = run || this.run;
    const win = Array.isArray(step.mechanical_window_s)
      ? step.mechanical_window_s
      : [Number(step.t_start_s ?? step.t_start ?? 0), Number(step.t_end_s ?? step.t_end ?? 0)];
    const w0 = Number(win[0] ?? 0);
    const w1 = Number(win[1] ?? w0);
    const tSec = w0 + p * (w1 - w0);

    const events = Array.isArray(step.mechanical_events) ? step.mechanical_events : [];
    const initialMounts =
      step.carrier_mounts_start || activeRun?.plate_analysis_mechanics?.initial_mounts || null;
    const evalState = evaluateMechanicalState(events, tSec, { initial_mounts: initialMounts });

    // 1. Update all 8 station access/process/fault states cleanly.
    for (const [aid, stRec] of this._stations.entries()) {
      const ds = evalState.devices?.[aid] || {
        open: 0,
        state: "idle",
        fault_locked: false,
        carrier_id: null,
        carrier_mounted: false,
      };
      this._applyStationState(stRec, ds, p);
    }

    // 2. Update all 4 PF400 arm joints + finger aperture.
    for (const [armId, armRec] of this._arms.entries()) {
      const aState = evalState.arms?.[armId];
      if (aState?.active && aState.trajectory_ref) {
        const traj = this.kinematics?.arm_trajectories?.[aState.trajectory_ref];
        const pose = traj ? sampleTrajectoryPose(traj, aState.u) : armRec.home;
        this._applyArmPose(armRec, pose);
        armRec.active = true;
        armRec.u = round4(aState.u);
        armRec.carrying = Boolean(aState.carrying);
        armRec.carrierId = aState.carrier_id || null;
        armRec.trajectoryRef = aState.trajectory_ref;
      } else {
        this._applyArmPose(armRec, armRec.home);
        armRec.active = false;
        armRec.u = 0;
        armRec.carrying = false;
        armRec.carrierId = null;
        armRec.trajectoryRef = null;
      }
    }

    // 3. Update twin-lane maglev mover coordinates.
    const tileMap = this.kinematics?.maglev_grid?.tiles || {};
    const mounts = evalState.carrier_mounts || {};
    const parked = this._parkedTiles(initialMounts, events, tSec);
    for (const [mId, mRec] of this._movers.entries()) {
      const mv = evalState.movers?.[mId];
      if (mv?.active && Array.isArray(mv.tiles) && mv.tiles.length >= 2) {
        const xz = sampleTilePathXZ(mv.tiles, tileMap, mv.u);
        if (xz) mRec.group.position.set(xz[0], MOVER_HEIGHT_Y_M, xz[1]);
        mRec.active = true;
        mRec.u = round4(mv.u);
        mRec.carrierId = mv.carrier_id || null;
      } else {
        mRec.active = false;
        mRec.u = 0;
        // The spare mover on a single-plate run stays at the east wait bay.
        const tile = parked.get(mId) ?? (mId === "mover_6" ? "wait_east" : "wait_west");
        const pt = tileMap[tile]?.position_m;
        if (pt) mRec.group.position.set(Number(pt[0]), MOVER_HEIGHT_Y_M, Number(pt[2]));
        const ownedCid = Object.keys(mounts).find(cid =>
          this._carrierMovers[cid] === mId && mounts[cid] === `dock:${tile}`
        );
        mRec.carrierId = ownedCid || null;
      }
    }

    // 4. Enforce strict single-parent attachment for every runtime plate (zero double ghosts or floating plates).
    for (const [cid, pRec] of this._plates.entries()) {
      const mount = mounts[cid] || null;
      pRec.mount = mount;
      if (!mount) {
        pRec.mesh.removeFromParent();
        pRec.mesh.visible = false;
        pRec.parentName = null;
        pRec.parentNode = null;
        continue;
      }
      let attached = false;
      if (mount.startsWith("arm_tcp:")) {
        const armId = mount.slice("arm_tcp:".length);
        const armRec = this._arms.get(armId);
        const aState = evalState.arms?.[armId];
        const anchor = aState?.trajectory_ref ? this._tcpAnchors.get(aState.trajectory_ref) : null;
        if (armRec?.tcpSlot && anchor) {
          armRec.tcpSlot.add(pRec.mesh);
          pRec.mesh.position.copy(anchor.pos);
          pRec.mesh.quaternion.copy(anchor.quat);
          pRec.mesh.visible = true;
          pRec.parentName = `arm_tcp:${armId}`;
          pRec.parentNode = armRec.tcp?.name || "pf400__tcp";
          attached = true;
        }
      } else if (mount.startsWith("station:")) {
        const aid = mount.slice("station:".length);
        const stRec = this._stations.get(aid);
        if (stRec?.seatAnchor) {
          stRec.seatAnchor.add(pRec.mesh);
          pRec.mesh.position.set(0, 0, 0);
          pRec.mesh.quaternion.identity();
          pRec.mesh.visible = true;
          pRec.parentName = `station:${aid}`;
          pRec.parentNode = stRec.seatParentNode?.name || stRec.seatAnchor.name;
          attached = true;
        }
      } else if (mount.startsWith("mover:") || mount.startsWith("dock:")) {
        const mId = mount.startsWith("mover:") ? mount.slice("mover:".length) : this._carrierMovers[cid];
        const mRec = mId ? this._movers.get(mId) : null;
        if (mRec?.seatSlot) {
          mRec.seatSlot.add(pRec.mesh);
          pRec.mesh.position.set(0, 0, 0);
          pRec.mesh.quaternion.identity();
          pRec.mesh.visible = true;
          pRec.parentName = mId;
          pRec.parentNode = mRec.seatSlot.name;
          attached = true;
        }
      }
      if (!attached) {
        pRec.mesh.removeFromParent();
        pRec.mesh.visible = false;
        pRec.parentName = null;
        pRec.parentNode = null;
      }
    }

    this.assembly.root.updateMatrixWorld(true);
    this._lastState = evalState;
    this._lastStep = step;
    this._lastPhase = p;
    this._lastTSec = tSec;

    if (this._camMode === "follow") this._applyFollowCamera();
    this.scene?.lighting?.invalidate?.();
    this.scene?.drawSoon?.();
    return mounts;
  }

  /** Return a deterministic inspection snapshot of arms, devices, movers, and plates. */
  getSnapshot() {
    if (this.assembly?.root) this.assembly.root.updateMatrixWorld(true);
    const arms = {};
    for (const [armId, rec] of this._arms.entries()) {
      let tcpWorldPos = null;
      if (rec.tcp) {
        rec.tcp.getWorldPosition(_tmpVec);
        tcpWorldPos = roundVec3(_tmpVec);
      }
      arms[armId] = {
        active: rec.active,
        u: rec.u,
        carrying: rec.carrying,
        carrier_id: rec.carrierId,
        trajectory_ref: rec.trajectoryRef,
        pose: { ...rec.currentPose },
        tcpWorldPos,
      };
    }

    const devices = {};
    const stationAlignmentAudit = {};
    const auditAxis = new Vector3();
    for (const [aid, stRec] of this._stations.entries()) {
      devices[aid] = {
        open: stRec.open,
        state: stRec.state,
        fault_locked: stRec.faultLocked,
        fault_led_visible: Boolean(stRec.faultLed?.visible),
        carrier_id: stRec.carrierId,
      };
      let yawErrorDeg = null;
      if (stRec.seatAnchor) {
        stRec.seatAnchor.getWorldQuaternion(_tmpQuat);
        auditAxis.set(1, 0, 0).applyQuaternion(_tmpQuat);
        const actualYaw = Math.atan2(-auditAxis.z, auditAxis.x);
        const expectedYaw = (Number(stRec.spec?.plate_yaw_deg ?? 0) * Math.PI) / 180;
        const diff = normalizeAngleRad(actualYaw - expectedYaw);
        const modPi = Math.abs(((diff % Math.PI) + Math.PI) % Math.PI);
        const acuteRad = Math.min(modPi, Math.PI - modPi);
        yawErrorDeg = Math.round(((acuteRad * 180) / Math.PI) * 1000) / 1000;
      }
      const dNodes = stRec.dummyNodes || [];
      const visibleDummyCount = dNodes.filter((n) => n && (n.visible || isObjectTreeVisible(n))).length;
      stationAlignmentAudit[aid] = {
        yawErrorDeg,
        visibleDummyCount,
        dummyNodeCount: dNodes.length,
      };
    }

    const movers = {};
    for (const [mId, mRec] of this._movers.entries()) {
      mRec.group.getWorldPosition(_tmpVec);
      movers[mId] = {
        active: mRec.active,
        u: mRec.u,
        carrier_id: mRec.carrierId,
        worldPos: roundVec3(_tmpVec),
      };
    }

    const plates = {};
    for (const [cid, pRec] of this._plates.entries()) {
      let worldPos = null;
      if (pRec.mesh.parent) {
        pRec.mesh.getWorldPosition(_tmpVec);
        worldPos = roundVec3(_tmpVec);
      }
      plates[cid] = {
        mount: pRec.mount,
        parentName: pRec.parentName,
        parentNode: pRec.parentNode,
        visible: pRec.mesh.visible,
        worldPos,
      };
    }

    return {
      topology: "plate_analysis_cell",
      stepIndex: this._lastStep?.index ?? null,
      action: this._lastStep?.action ?? null,
      phase: round4(this._lastPhase),
      tSec: round4(this._lastTSec),
      cameraMode: this._camMode,
      arms,
      devices,
      stationAlignmentAudit,
      movers,
      plates,
    };
  }

  /** Restore static preview pose, detach runtime objects, and remove debug hooks cleanly. */
  dispose() {
    if (this.disposed) return;
    this.disposed = true;

    for (const pRec of this._plates.values()) {
      pRec.mesh.removeFromParent();
    }
    this._plates.clear();

    for (const stRec of this._stations.values()) {
      this._resetStationPose(stRec);
      stRec.seatAnchor.removeFromParent();
      if (stRec.faultLed) {
        stRec.faultLed.removeFromParent();
        stRec.faultLed.geometry.dispose();
        stRec.faultLed.material.dispose();
      }
    }
    this._stations.clear();

    for (const armRec of this._arms.values()) {
      for (const j of [armRec.j1, armRec.j2, armRec.j3, armRec.j4, armRec.fingerL, armRec.fingerR]) {
        if (!j) continue;
        j.node.position.copy(j.pos);
        j.node.quaternion.copy(j.quat);
      }
      armRec.tcpSlot.removeFromParent();
    }
    this._arms.clear();
    this._tcpAnchors.clear();

    for (const mRec of this._movers.values()) {
      mRec.seatSlot.removeFromParent();
    }
    this._movers.clear();

    for (const item of this._savedMovers) {
      item.group.visible = item.visible;
      item.group.position.copy(item.pos);
    }
    this._savedMovers = [];

    for (const item of this._savedOnboards) {
      item.group.visible = item.visible;
    }
    this._savedOnboards = [];

    for (const item of this._savedDummies) {
      item.node.visible = item.visible;
    }
    this._savedDummies = [];

    for (const item of this._savedInserts) {
      item.node.position.copy(item.pos);
      item.node.quaternion.copy(item.quat);
    }
    this._savedInserts = [];

    if (this._controlsStartHandler && this.scene?.controls) {
      this.scene.controls.removeEventListener("start", this._controlsStartHandler);
    }
    this._controlsStartHandler = null;
    this._camBar?.remove();
    this._camBar = null;
    this._camButtons = [];

    if (globalThis.__labdojoPlateAnalysisDebug?.player === this) {
      delete globalThis.__labdojoPlateAnalysisDebug;
    }
    this.bound = false;
    this.scene = null;
    this.assembly = null;
    this.run = null;
    this.overlayRoot = null;
  }
}

export async function bindPlateAnalysisPlayer(scene, run, options = {}) {
  const player = new PlateAnalysisPlayer();
  return player.bind(scene, run, options);
}
