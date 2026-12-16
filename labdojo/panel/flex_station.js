// Runtime deck labware, mounted tips and motion playback for the three Opentrons Flex variants.
// All meshes live inside a dedicated helper Group attached to the scene (never inside the Flex
// model subtree), so model bounding boxes, framing and remounting remain invariant (AGENTS A15).
// Shadow flags are set directly on the helper meshes; lighting stays independent.

import {
  Box3, BoxGeometry, CylinderGeometry, Group, InstancedMesh, LatheGeometry, Matrix4,
  Mesh, MeshStandardMaterial, Vector2, Vector3,
} from "three";

export const FLEX_ASSETS = new Set([
  "liquid_handler",
  "liquid_handler_8ch",
  "liquid_handler_96",
]);

const DEFAULT_CHANNELS = {
  liquid_handler: 1,
  liquid_handler_8ch: 8,
  liquid_handler_96: 96,
};

const ROWS = "ABCDEFGH";
const RACK_COLUMNS = 12;
const RACK_CAPACITY = ROWS.length * RACK_COLUMNS;
const ZERO_MATRIX = new Matrix4().makeScale(0, 0, 0);
const MOTION_AXES = { gantry_y: "y", carriage_x: "x", carriage_z: "z" };
const MIN_SEGMENT_MS = 350;
const MAX_PLAYBACK_MS = 9000;

function motionClock(segments, started) {
  // Preserve short segments when compressing long runs. If the floor alone exceeds the cap,
  // split the available playback time evenly across the segments.
  const floorMs = Math.min(MIN_SEGMENT_MS, MAX_PLAYBACK_MS / segments.length);
  const extraMs = segments.map((segment) => Math.max(0, segment.duration_s * 1000 - floorMs));
  const extraTotal = extraMs.reduce((sum, ms) => sum + ms, 0);
  const scale = Math.min(1, (MAX_PLAYBACK_MS - floorMs * segments.length) / (extraTotal || 1));
  let nextStart = started;
  const timeline = segments.map((segment, index) => {
    const wallStart = nextStart;
    const durationMs = floorMs + extraMs[index] * scale;
    nextStart += durationMs;
    return { ...segment, wallStart, durationMs };
  });
  return (t_s) => {
    const segment = timeline.find((part) => t_s <= part.finished_s) ?? timeline.at(-1);
    const fraction = (t_s - segment.started_s) / (segment.finished_s - segment.started_s);
    return segment.wallStart + Math.min(1, Math.max(0, fraction)) * segment.durationMs;
  };
}

function findNode(model, name, missing) {
  if (!name) return null;
  const node = model.getObjectByName(name);
  if (!node && missing) missing.add(name);
  return node || null;
}

function defaultNozzleNames(channels) {
  if (channels === 1) return ["flex__pipette__nozzle"];
  if (channels === 8) return Array.from(ROWS, (row) => `flex__pipette_8ch__nozzle_${row.toLowerCase()}1`);
  const names = [];
  for (let col = 1; col <= RACK_COLUMNS; col++) {
    const colStr = String(col).padStart(2, "0");
    for (const row of ROWS) names.push(`flex__pipette_96ch__nozzle_${row.toLowerCase()}${colStr}`);
  }
  return names;
}

function nodeOriginInFrame(node, frameRoot) {
  frameRoot.updateMatrixWorld(true);
  const invRoot = frameRoot.matrixWorld.clone().invert();
  const rel = new Matrix4().multiplyMatrices(invRoot, node.matrixWorld);
  return new Vector3().setFromMatrixPosition(rel);
}

// Compute a nozzle's bottom face center in flex__pipette local space (Z-up, meters).
function nozzleFaceInPipette(nozzleNode, pipetteNode) {
  pipetteNode.updateMatrixWorld(true);
  const invPipette = pipetteNode.matrixWorld.clone().invert();
  const box = new Box3();
  const tempBox = new Box3();
  const relMatrix = new Matrix4();
  nozzleNode.traverse((child) => {
    if (!child.isMesh || !child.geometry) return;
    if (!child.geometry.boundingBox) child.geometry.computeBoundingBox();
    tempBox.copy(child.geometry.boundingBox);
    relMatrix.multiplyMatrices(invPipette, child.matrixWorld);
    tempBox.applyMatrix4(relMatrix);
    box.union(tempBox);
  });
  if (box.isEmpty()) {
    relMatrix.multiplyMatrices(invPipette, nozzleNode.matrixWorld);
    return new Vector3().setFromMatrixPosition(relMatrix);
  }
  return new Vector3(
    (box.min.x + box.max.x) / 2,
    (box.min.y + box.max.y) / 2,
    box.min.z,
  );
}

// Build a 200 uL tip geometry in Z-up coordinates: top rim at z = 0, lower tip at z = -length.
// OEM constants (TIP_MM): length = 58.35 mm, upper_diameter = 5.59 mm.
// Preview estimates: lower_diameter_estimate = 1.0 mm, straight_upper_length_estimate = 6.0 mm,
// collar lip height = 1.6 mm, collar outer radius = 1.12 * upperR (< pitch / 2 = 4.5 mm).
function buildTipGeometry(tipMm) {
  const length = tipMm.length / 1000;
  const upperR = tipMm.upper_diameter / 2000;
  const lowerR = tipMm.lower_diameter_estimate / 2000;
  const straight = Math.min(tipMm.straight_upper_length_estimate / 1000, length * 0.5);
  const collarH = Math.min(0.0016, straight * 0.4); // preview estimate: upper collar lip height
  const collarOuterR = upperR * 1.12; // preview estimate: flared collar outer radius
  const points = [
    new Vector2(lowerR * 0.6, -length),
    new Vector2(lowerR, -length),
    new Vector2(upperR, -straight),
    new Vector2(upperR, -collarH),
    new Vector2(collarOuterR, -collarH),
    new Vector2(collarOuterR, 0),
    new Vector2(upperR * 0.82, 0),
  ];
  const geometry = new LatheGeometry(points, 12);
  // LatheGeometry revolves around +Y; rotateX(+PI/2) maps +Y to +Z so y in [-length, 0] -> z in [-length, 0].
  geometry.rotateX(Math.PI / 2);
  geometry.computeBoundingBox();
  return geometry;
}

function disposeGroup(group) {
  const resources = new Set();
  group.traverse((node) => {
    if (!node.isMesh && !node.isLine) return;
    if (node.geometry) resources.add(node.geometry);
    for (const material of [node.material].flat()) {
      if (!material) continue;
      resources.add(material);
      for (const value of Object.values(material)) {
        if (value?.isTexture) resources.add(value);
      }
    }
  });
  for (const resource of resources) resource.dispose();
}

function addBox(parent, size, pos, material, { castShadow = true, receiveShadow = true } = {}) {
  const mesh = new Mesh(new BoxGeometry(size[0], size[1], size[2]), material);
  mesh.position.set(pos[0], pos[1], pos[2]);
  mesh.castShadow = castShadow;
  mesh.receiveShadow = receiveShadow;
  parent.add(mesh);
  return mesh;
}

function buildTipRack(item, slotPos, geomMm, tipGeometry, tipMaterial) {
  // OEM constants: TIP_RACK_MM.size (127.75 x 85.75 x 99.0 mm, total height including seated tips),
  // TIP_RACK_MM.pitch (9.0 mm), TIP_MM.overlap (10.5 mm), TIP_MM.upper_diameter (5.59 mm).
  // ChemLab GLB measurement: PREVIEW_SLOT_MM.seating_offset_z (3.5 mm).
  const [sx, sy, sz] = geomMm.tip_rack.size.map((v) => v / 1000);
  const seatingZ = geomMm.preview_slot.seating_offset_z / 1000;
  const pitch = geomMm.tip_rack.pitch / 1000;
  const tipOverlap = geomMm.tip.overlap / 1000;
  const holeR = geomMm.tip.upper_diameter / 2000;

  // Preview estimates (not specified separately in OEM labware JSON):
  // Deck plate top sits at sz - tipOverlap (88.5 mm) so seated tip collars protrude by tipOverlap (10.5 mm),
  // exposing the 6.0 mm straight upper section plus 4.5 mm of tapered barrel, while pickup nozzle face stops at deckTopZ.
  const deckTopZ = sz - tipOverlap; // preview estimate derived from OEM size[2] - tipOverlap (88.5 mm)
  const skirtH = Math.min(0.014, deckTopZ * 0.2); // preview estimate: base skirt height (14 mm)
  const topH = 0.005; // preview estimate: perforated deck plate thickness (5 mm)
  const wallT = 0.004; // preview estimate: rack side wall thickness (4 mm)
  const midH = Math.max(0.004, deckTopZ - skirtH - topH);
  const holeDepth = 0.001; // preview estimate: dark well disc thickness (1 mm)
  const holeLift = 0.0002; // preview estimate: 0.2 mm lift above deckTopZ to prevent z-fighting

  const group = new Group();
  group.name = item.node;
  group.position.set(slotPos.x, slotPos.y, slotPos.z + seatingZ);

  const body = new Group();
  body.name = `${item.node}__body`;
  const baseMat = new MeshStandardMaterial({ color: 0x2a3441, roughness: 0.58, metalness: 0.08 });
  const deckMat = new MeshStandardMaterial({ color: 0x4c5d70, roughness: 0.52, metalness: 0.06 });
  // Base skirt, side walls and lowered deck plate (top at deckTopZ, below total tip height sz).
  addBox(body, [sx, sy, skirtH], [0, 0, skirtH / 2], baseMat);
  addBox(body, [wallT, sy, midH], [-(sx - wallT) / 2, 0, skirtH + midH / 2], baseMat);
  addBox(body, [wallT, sy, midH], [(sx - wallT) / 2, 0, skirtH + midH / 2], baseMat);
  addBox(body, [sx - 2 * wallT, wallT, midH], [0, -(sy - wallT) / 2, skirtH + midH / 2], baseMat);
  addBox(body, [sx - 2 * wallT, wallT, midH], [0, (sy - wallT) / 2, skirtH + midH / 2], baseMat);
  const deckPlate = addBox(body, [sx, sy, topH], [0, 0, deckTopZ - topH / 2], deckMat);
  deckPlate.name = `${item.node}__deck_plate`;
  group.add(body);

  // Visible dark holes on the deck plate so emptied columns/wells read clearly once tips are picked.
  const holeGeo = new CylinderGeometry(holeR, holeR, holeDepth, 16);
  holeGeo.rotateX(Math.PI / 2);
  holeGeo.computeBoundingBox();
  const holeMat = new MeshStandardMaterial({ color: 0x141a22, roughness: 0.92, metalness: 0.0 });
  const holes = new InstancedMesh(holeGeo, holeMat, RACK_CAPACITY);
  holes.name = `${item.node}__holes`;
  holes.castShadow = false;
  holes.receiveShadow = true;
  holes.frustumCulled = false;

  const tips = new InstancedMesh(tipGeometry, tipMaterial, RACK_CAPACITY);
  tips.name = `${item.node}__tips`;
  tips.castShadow = true;
  tips.receiveShadow = true;
  tips.frustumCulled = false;

  const tipTopZ = sz;
  const holeCenterZ = deckTopZ - holeDepth / 2 + holeLift;
  const matrices = [];
  for (let i = 0; i < RACK_CAPACITY; i++) {
    const rowIdx = i % ROWS.length;
    const col = Math.floor(i / ROWS.length) + 1;
    const x = (col - 6.5) * pitch;
    const y = (3.5 - rowIdx) * pitch;
    holes.setMatrixAt(i, new Matrix4().makeTranslation(x, y, holeCenterZ));
    const m = new Matrix4().makeTranslation(x, y, tipTopZ);
    matrices.push(m);
    tips.setMatrixAt(i, m);
  }
  holes.instanceMatrix.needsUpdate = true;
  tips.instanceMatrix.needsUpdate = true;
  group.add(holes);
  group.add(tips);

  return { slot: item.slot, group, body, deckPlate, holes, tips, matrices };
}

function buildReservoir(item, slotPos, geomMm) {
  const [sx, sy, sz] = geomMm.reservoir.size.map((v) => v / 1000);
  const [ox, oy] = geomMm.reservoir.opening_xy.map((v) => v / 1000);
  const bottomZ = geomMm.reservoir.well_bottom_z / 1000;
  const seatingZ = geomMm.preview_slot.seating_offset_z / 1000;

  const group = new Group();
  group.name = item.node;
  group.position.set(slotPos.x, slotPos.y, slotPos.z + seatingZ);

  const wallMat = new MeshStandardMaterial({ color: 0xe2e7ee, roughness: 0.42, metalness: 0.04 });
  const wallX = Math.max(0.002, (sx - ox) / 2);
  const wallY = Math.max(0.002, (sy - oy) / 2);
  const wallH = Math.max(0.002, sz - bottomZ);

  addBox(group, [sx, sy, bottomZ], [0, 0, bottomZ / 2], wallMat);
  addBox(group, [wallX, sy, wallH], [-(sx - wallX) / 2, 0, bottomZ + wallH / 2], wallMat);
  addBox(group, [wallX, sy, wallH], [(sx - wallX) / 2, 0, bottomZ + wallH / 2], wallMat);
  addBox(group, [ox, wallY, wallH], [0, -(sy - wallY) / 2, bottomZ + wallH / 2], wallMat);
  addBox(group, [ox, wallY, wallH], [0, (sy - wallY) / 2, bottomZ + wallH / 2], wallMat);

  const isDye = item.stock === "dye";
  const liquidMat = new MeshStandardMaterial({
    color: isDye ? 0x2c6fbb : 0x9ecae8,
    roughness: 0.25,
    metalness: 0.02,
  });
  const liquidH = Math.min(0.018, wallH * 0.55);
  addBox(group, [ox - 0.002, oy - 0.002, liquidH], [0, 0, bottomZ + liquidH / 2], liquidMat, {
    castShadow: false,
    receiveShadow: true,
  });

  return group;
}

function buildTrash(trash, slotPos, geomMm) {
  const [tx, ty, tz] = geomMm.trash.addressable_size.map((v) => v / 1000);
  const [dxMm, dyMm] = trash.center_offset_xy_mm || [0, 0];
  const seatingZ = geomMm.preview_slot.seating_offset_z / 1000;

  const group = new Group();
  group.name = trash.node;
  group.position.set(slotPos.x + dxMm / 1000, slotPos.y + dyMm / 1000, slotPos.z + seatingZ);

  const binMat = new MeshStandardMaterial({ color: 0x4b5563, roughness: 0.65, metalness: 0.1 });
  const wallT = 0.004;
  const floorT = 0.004;
  const wallH = Math.max(0.004, tz - floorT);

  addBox(group, [tx, ty, floorT], [0, 0, floorT / 2], binMat);
  addBox(group, [wallT, ty, wallH], [-(tx - wallT) / 2, 0, floorT + wallH / 2], binMat);
  addBox(group, [wallT, ty, wallH], [(tx - wallT) / 2, 0, floorT + wallH / 2], binMat);
  addBox(group, [tx - 2 * wallT, wallT, wallH], [0, -(ty - wallT) / 2, floorT + wallH / 2], binMat);
  addBox(group, [tx - 2 * wallT, wallT, wallH], [0, (ty - wallT) / 2, floorT + wallH / 2], binMat);

  return group;
}

export class FlexStation {
  constructor({ model, deviceId, asset, channels, pipette, nozzleFaces, missing }) {
    this.model = model;
    this.deviceId = deviceId;
    this.asset = asset;
    this.channels = channels;
    this.pipette = pipette;
    this.nozzleFaces = nozzleFaces;
    this.missing = missing;
    this.motionNodes = Object.entries(MOTION_AXES).map(([key, axis]) => ({
      key, axis, node: findNode(model, `flex__${key}`, missing),
    }));
    this.restPose = Object.fromEntries(this.motionNodes.map(({ key, axis, node }) => [key, node?.position[axis]]));
    this.playback = null;

    this.helpers = new Group();
    this.helpers.name = `flex_helpers__${deviceId}`;
    this.deckGroup = new Group();
    this.deckGroup.name = `flex_deck__${deviceId}`;
    this.headGroup = new Group();
    this.headGroup.name = `flex_head__${deviceId}`;
    this.helpers.add(this.deckGroup, this.headGroup);

    this.deckKey = null;
    this.tipGeometry = null;
    this.tipMaterial = null;
    this.racks = new Map();
    this.headTips = null;
    this.headTipMatrices = [];
    this.overlapM = 0;

    this.syncTransforms();
  }

  syncTransforms() {
    this.model.updateMatrixWorld(true);
    this.model.matrixWorld.decompose(this.deckGroup.position, this.deckGroup.quaternion, this.deckGroup.scale);
    this.deckGroup.updateMatrixWorld(true);
    if (this.pipette) {
      this.pipette.matrixWorld.decompose(this.headGroup.position, this.headGroup.quaternion, this.headGroup.scale);
      this.headGroup.updateMatrixWorld(true);
    }
    this.helpers.visible = this.model.visible;
  }

  _clearVisuals() {
    disposeGroup(this.deckGroup);
    disposeGroup(this.headGroup);
    this.deckGroup.clear();
    this.headGroup.clear();
    this.racks.clear();
    this.headTips = null;
    this.headTipMatrices = [];
    this.tipGeometry = null;
    this.tipMaterial = null;
    this.deckKey = null;
  }

  _ensureDeck(panelFlex) {
    const deck = panelFlex?.deck;
    const geomMm = deck?.geometry_mm;
    if (!deck || !geomMm) return false;

    const key = JSON.stringify({
      racks: deck.tip_racks,
      reservoirs: deck.reservoirs,
      trash: deck.trash,
      geomMm,
      channels: panelFlex.channels ?? this.channels,
    });
    if (key === this.deckKey) return true;

    this._clearVisuals();
    this.deckKey = key;
    this.overlapM = geomMm.tip.overlap / 1000;
    this.tipGeometry = buildTipGeometry(geomMm.tip);
    this.tipMaterial = new MeshStandardMaterial({
      color: 0xf0f6fc,
      roughness: 0.28,
      metalness: 0.02,
      transparent: true,
      opacity: 0.78,
      depthWrite: true,
    });

    for (const item of deck.tip_racks || []) {
      const slotNode = findNode(this.model, item.slot_node, this.missing);
      if (!slotNode) continue;
      const slotPos = nodeOriginInFrame(slotNode, this.model);
      const rack = buildTipRack(item, slotPos, geomMm, this.tipGeometry, this.tipMaterial);
      this.deckGroup.add(rack.group);
      this.racks.set(item.slot, rack);
    }

    for (const item of deck.reservoirs || []) {
      const slotNode = findNode(this.model, item.slot_node, this.missing);
      if (!slotNode) continue;
      const slotPos = nodeOriginInFrame(slotNode, this.model);
      this.deckGroup.add(buildReservoir(item, slotPos, geomMm));
    }

    if (deck.trash) {
      const slotNode = findNode(this.model, deck.trash.slot_node, this.missing);
      if (slotNode) {
        const slotPos = nodeOriginInFrame(slotNode, this.model);
        this.deckGroup.add(buildTrash(deck.trash, slotPos, geomMm));
      }
    }

    if (this.pipette && this.nozzleFaces && this.nozzleFaces.length === this.channels) {
      const headTips = new InstancedMesh(this.tipGeometry, this.tipMaterial, this.channels);
      headTips.name = panelFlex.head?.tips_node || "flex_head__tips";
      headTips.castShadow = true;
      headTips.receiveShadow = true;
      headTips.frustumCulled = false;
      this.headTipMatrices = this.nozzleFaces.map((face) =>
        new Matrix4().makeTranslation(face.x, face.y, face.z + this.overlapM));
      for (let i = 0; i < this.channels; i++) headTips.setMatrixAt(i, ZERO_MATRIX);
      headTips.instanceMatrix.needsUpdate = true;
      this.headGroup.add(headTips);
      this.headTips = headTips;
    }

    return true;
  }

  _setPose(from, to = from, fraction = 0) {
    for (const { key, axis, node } of this.motionNodes) {
      if (node) node.position[axis] = from[key] + (to[key] - from[key]) * fraction;
    }
  }

  _tipState(panelFlex) {
    return {
      mounted: new Set(panelFlex.mounted || []),
      rackEmpty: new Map([...this.racks.keys()].map((slot) => [slot, new Set(panelFlex.rack_empty?.[slot] || [])])),
    };
  }

  _applyTipEvent(tips, { pick, eject }, reverse = false) {
    if (pick) {
      const empty = tips.rackEmpty.get(pick.rack);
      for (const slot of pick.slots) reverse ? empty?.delete(slot) : empty?.add(slot);
      for (const channel of pick.channels) reverse ? tips.mounted.delete(channel) : tips.mounted.add(channel);
    } else if (eject) {
      for (const channel of eject.channels) reverse ? tips.mounted.add(channel) : tips.mounted.delete(channel);
    }
  }

  _renderTips({ rackEmpty, mounted }) {
    for (const [slot, rack] of this.racks) {
      const empty = rackEmpty.get(slot);
      for (let i = 0; i < RACK_CAPACITY; i++) {
        rack.tips.setMatrixAt(i, empty.has(i) ? ZERO_MATRIX : rack.matrices[i]);
      }
      rack.tips.instanceMatrix.needsUpdate = true;
    }

    if (this.headTips) {
      for (let i = 0; i < this.channels; i++) {
        this.headTips.setMatrixAt(i, mounted.has(i + 1) ? this.headTipMatrices[i] : ZERO_MATRIX);
      }
      this.headTips.instanceMatrix.needsUpdate = true;
    }
  }

  setState(panelFlex, { immediate = false, stateIsStart = false } = {}) {
    this.playback = null;
    const { rest_pose: rest = this.restPose, frames = [], events = [], segments = [] } = panelFlex?.motion ?? {};
    this._setPose(rest);
    if (panelFlex && this._ensureDeck(panelFlex)) {
      const finalTips = this._tipState(panelFlex);
      // The pipeline's start event carries the pre-transfer inventory. The Flex demo
      // carries the finalized inventory, so its start pose needs the inverse tip events.
      if (stateIsStart) for (const event of events) this._applyTipEvent(finalTips, event);
      const finalFrame = frames.at(-1) ?? rest;
      if (!immediate && frames.length > 1 && segments.length && this.motionNodes.every(({ node }) => node)) {
        const tips = this._tipState(panelFlex);
        if (!stateIsStart) {
          for (let i = events.length - 1; i >= 0; i--) this._applyTipEvent(tips, events[i], true);
        }
        const wallTime = motionClock(segments, performance.now());
        const frameTimes = frames.map((frame) => wallTime(frame.t_s));
        const eventTimes = events.map((event) => wallTime(event.t_s));
        this.playback = { frames, frameTimes, events, eventTimes, tips, finalTips, frameIndex: 0, eventIndex: 0 };
        this._setPose(frames[0]);
        this._renderTips(tips);
      } else {
        this._setPose(finalFrame);
        this._renderTips(finalTips);
      }
    }
    this.syncTransforms();
  }

  update(now) {
    const playback = this.playback;
    if (playback) {
      const { frames, frameTimes, events, eventTimes, tips, finalTips } = playback;
      if (now >= frameTimes.at(-1)) {
        this._setPose(frames.at(-1));
        this._renderTips(finalTips);
        this.playback = null;
      } else {
        while (now >= frameTimes[playback.frameIndex + 1]) playback.frameIndex++;
        const i = playback.frameIndex;
        const fraction = Math.max(0, (now - frameTimes[i]) / (frameTimes[i + 1] - frameTimes[i]));
        this._setPose(frames[i], frames[i + 1], fraction);
        const firstEvent = playback.eventIndex;
        while (now >= eventTimes[playback.eventIndex]) {
          this._applyTipEvent(tips, events[playback.eventIndex++]);
        }
        if (playback.eventIndex !== firstEvent) this._renderTips(tips);
      }
    }
    this.syncTransforms();
    // Keep requesting frames during dwell poses so playback reaches the next event.
    return Boolean(playback);
  }

  playbackMs() {
    return this.playback ? Math.max(0, this.playback.frameTimes.at(-1) - performance.now()) : 0;
  }

  dispose() {
    this._clearVisuals();
    this.helpers.removeFromParent();
  }
}

export function bindFlexStation(model, deviceId, device, missing) {
  if (!model || !device || !FLEX_ASSETS.has(device.asset)) return null;
  if (Math.abs(device.yaw_rad ?? 0) > 1e-6) {
    if (missing) missing.add(`${deviceId}:nonzero_yaw`);
    return null;
  }
  const channels = device.view?.pipette?.channels ?? device.parameters?.channels ?? DEFAULT_CHANNELS[device.asset];
  const pipette = findNode(model, "flex__pipette", missing);
  const nozzleNames = defaultNozzleNames(channels);
  const nozzleNodes = nozzleNames.map((name) => findNode(model, name, missing));
  const hasAllNozzles = Boolean(pipette) && nozzleNodes.every(Boolean);
  const nozzleFaces = hasAllNozzles
    ? nozzleNodes.map((node) => nozzleFaceInPipette(node, pipette))
    : null;

  return new FlexStation({
    model,
    deviceId,
    asset: device.asset,
    channels,
    pipette,
    nozzleFaces,
    missing,
  });
}
