// Assembly manifests in the panel: several modules (GLB models, procedural parts, pending placeholders) composed
// into one scene and played without state, either as a timed loop (tracks) or as staged inspection parts, with
// plates handed between parents (holds). The format and every rule here are in docs/design/assembly_format.md; the panel
// reads only the normalized JSON of section 4 (GET /api/assembly/<id>) and never parses TOML. tools/assembly.py evaluates
// the same rules, so worldMatrix() must agree with it.
import {
  BoxGeometry, CylinderGeometry, EdgesGeometry, Group, LineBasicMaterial, LineSegments,
  Matrix4, Mesh, MeshStandardMaterial, Quaternion, Vector3,
} from "three";
import { loadSbs96Plate, makeSbs96Plate } from "./sbs96_plate.js";
import { loadPanelModel } from "./sbs96_preview_models.js";

const AXES = { x: new Vector3(1, 0, 0), y: new Vector3(0, 1, 0), z: new Vector3(0, 0, 1) };
const turn = new Quaternion();

function treeResources(roots) {
  const resources = new Set();
  for (const root of roots) root.traverse((node) => {
    if (!node.geometry || !node.material) return;
    if (!node.geometry.userData?.sharedAsset) resources.add(node.geometry);
    for (const material of [node.material].flat()) {
      if (!material || material.userData?.sharedAsset) continue;
      resources.add(material);
      for (const value of Object.values(material)) {
        if (value?.isTexture && !value.userData?.sharedAsset) resources.add(value);
      }
    }
  });
  return resources;
}

function disposeTree(root) {
  for (const resource of treeResources([root])) resource.dispose();
}

// The id is the file stem of view.assembly ("models/workcells/<id>/<id>.toml").
export function assemblyUrl(view) {
  const id = view.assembly.split("/").pop().replace(/\.toml$/, "");
  return `/api/assembly/${encodeURIComponent(id)}`;
}

// Key cache by the active fetch function so browser sessions reuse manifests while mocked fetch tests stay isolated.
const assemblyManifestCaches = new WeakMap();

function manifestCacheFor(fetchFn) {
  let cache = assemblyManifestCaches.get(fetchFn);
  if (!cache) {
    cache = new Map();
    assemblyManifestCaches.set(fetchFn, cache);
  }
  return cache;
}

export async function fetchAssembly(view) {
  const url = assemblyUrl(view);
  const fetchFn = fetch;
  const cache = manifestCacheFor(fetchFn);
  let pending = cache.get(url);
  if (!pending) {
    pending = fetchFn(url)
      .then(async (response) => {
        if (!response.ok) {
          const problems = response.status === 422 ? await response.json().catch(() => []) : [];
          const detail = [problems].flat().filter(Boolean).join("；");
          throw new Error(`装配清单 ${view.assembly} 返回 ${response.status}${detail ? `：${detail}` : ""}`);
        }
        return response.json();
      })
      .catch((error) => {
        cache.delete(url);
        throw error;
      });
    cache.set(url, pending);
  }
  return pending;
}

// One inspection part bound to a node: rest and open pose (translation in the parent frame, rotation after the
// node's own). scene.js binds catalogue inspection parts with the same function.
export function inspectionPart(node, definition) {
  const position = node.position.clone();
  const quaternion = node.quaternion.clone();
  // Use the stop fitted to this decoded part for both single and assembled
  // views. Identically named nodes on other models keep their own travel.
  const travel = node.userData?.panelTravel ?? definition.translation_m ?? [0, 0, 0];
  const openPosition = position.clone().add(new Vector3(...travel));
  const openQuaternion = quaternion.clone();
  if (definition.axis) {
    const axis = new Vector3(...definition.axis).normalize();
    openQuaternion.multiply(new Quaternion().setFromAxisAngle(axis, definition.radians));
  }
  return { node, position, quaternion, openPosition, openQuaternion, open: false, stage: definition.stage || 0 };
}

function atPose(part, open) {
  return part.node.position.equals(open ? part.openPosition : part.position)
    && part.node.quaternion.equals(open ? part.openQuaternion : part.quaternion);
}

function material(color, extra = {}) {
  return new MeshStandardMaterial({ color, roughness: .7, ...extra });
}

function makeProcedural({ kind, size_m, radius_m, height_m, color }) {
  const geometry = kind === "cylinder"
    ? new CylinderGeometry(radius_m, radius_m, height_m, 32).translate(0, height_m / 2, 0)
    : new BoxGeometry(...size_m).translate(0, size_m[1] / 2, 0);
  return new Mesh(geometry, material(color || "#aeb7bd"));
}

function makePending([x, y, z]) {
  const box = new BoxGeometry(x, y, z).translate(0, y / 2, 0);
  const group = new Group();
  group.add(
    new Mesh(box, material(0x9aa9b3, { transparent: true, opacity: .16, depthWrite: false })),
    new LineSegments(new EdgesGeometry(box), new LineBasicMaterial({ color: 0x6b7c87, transparent: true, opacity: .85 })),
  );
  return group;
}

function sample(keys, interp, tau) {
  if (tau <= keys[0][0]) return keys[0][1];
  if (tau >= keys[keys.length - 1][0]) return keys[keys.length - 1][1];
  let index = 1;
  while (keys[index][0] <= tau) index++;
  const [t0, v0] = keys[index - 1], [t1, v1] = keys[index];
  if (interp === "step") return v0;
  let u = (tau - t0) / (t1 - t0);
  if (interp === "smooth") u = u * u * (3 - 2 * u);
  return v0 + (v1 - v0) * u;
}

function bindModelNodes(scene, content, parser, namedNodes, assemblyNodes, orientation) {
  const clones = [];
  content.traverse((node) => clones.push(node));
  let index = 0;
  scene.traverse((original) => {
    const clone = clones[index++];
    if (original === scene) return;
    const glbIndex = parser?.associations.get(original)?.nodes;
    const originalName = glbIndex === undefined ? original.userData.name : parser.json.nodes[glbIndex].name;
    // A GLB node can contain multiple primitive meshes. Only its glTF child nodes take part in inserts.
    if (glbIndex !== undefined || originalName || !parser) assemblyNodes.add(clone);
    const name = originalName || (!parser && original.name);
    if (name && !namedNodes.has(name)) namedNodes.set(name, clone);
  });
  if (!parser) return;

  // Inactive GLB nodes remain addressable by name, without adding their geometry to the default scene.
  const { nodes = [], scenes = [], scene: defaultScene = 0 } = parser.json;
  const childIds = new Set(nodes.flatMap(({ children = [] }) => children));
  const visibleRoots = new Set(scenes[defaultScene]?.nodes);
  const hidden = new Group();
  hidden.visible = false;
  const addInactive = (id, parent) => {
    const def = nodes[id];
    const node = new Group();
    node.name = def.name || "";
    if (def.matrix) node.applyMatrix4(new Matrix4().fromArray(def.matrix));
    else {
      if (def.translation) node.position.fromArray(def.translation);
      if (def.rotation) node.quaternion.fromArray(def.rotation);
      if (def.scale) node.scale.fromArray(def.scale);
    }
    parent.add(node);
    if (node.name && !namedNodes.has(node.name)) namedNodes.set(node.name, node);
    assemblyNodes.add(node);
    for (const child of def.children || []) addInactive(child, node);
  };
  nodes.forEach((_, id) => {
    if (!childIds.has(id) && !visibleRoots.has(id)) addInactive(id, hidden);
  });
  if (hidden.children.length) orientation.add(hidden);
}

export class Assembly {
  constructor(manifest) {
    this.manifest = manifest;
    this.kind = manifest.kind;
    this.period = manifest.period_s;
    this.root = new Group();
    this.root.name = manifest.id;
    this.instances = new Map();
    this.missing = [];
    this.animated = new Map();
    this.parts = [];
    this.plates = new Map();
  }

  // Compose the manifest. Each GLB URL is downloaded once per build; instances clone the loaded scene (geometry and
  // materials shared). A missing node is recorded in `missing` and its track, stage or hold skipped.
  static async build(manifest, loader) {
    const assembly = new this(manifest);
    const downloads = new Map();
    const templates = new Map();
    const template = (name) => {
      if (templates.has(name)) return templates.get(name);
      const part = manifest.parts[name];
      let next;
      if (part.type === "model") {
        if (!downloads.has(part.model)) downloads.set(part.model, loadPanelModel(loader, part.model));
        next = downloads.get(part.model);
      } else if (part.procedural?.kind === "plate") {
        next = loadSbs96Plate(loader).then(source => ({
          scene: makeSbs96Plate(source, { color: part.procedural.color }),
        }));
      } else {
        const scene = part.type === "pending" ? makePending(part.envelope_m) : makeProcedural(part.procedural);
        next = Promise.resolve({ scene });
      }
      templates.set(name, next);
      return next;
    };
    const loaded = await Promise.allSettled(manifest.instances.map(({ part }) => template(part)));
    const failure = loaded.find(({ status }) => status === "rejected");
    if (failure) {
      for (const result of new Set(loaded.map(({ value }) => value))) if (result) disposeTree(result.scene);
      throw failure.reason;
    }
    const instances = new Map(manifest.instances.map((instance, index) => [instance.name, [instance, loaded[index].value]]));
    const inserts = new Map();
    for (const insert of manifest.inserts || []) {
      if (!inserts.has(insert.instance)) inserts.set(insert.instance, []);
      inserts.get(insert.instance).push(insert);
    }
    const add = (name) => {
      if (assembly.instances.has(name)) return;
      const [instance, model] = instances.get(name);
      if (instance.parent) add(instance.parent.instance);
      assembly.addInstance(instance, model, inserts.get(name) || []);
    };
    for (const name of instances.keys()) add(name);
    assembly.hideNodes(manifest.hide || []);
    assembly.bind();
    assembly.reset();
    return assembly;
  }

  addInstance({ name, part, position_m = [0, 0, 0], yaw_deg = 0, parent }, { scene, parser }, inserts) {
    const group = new Group();
    group.name = name;
    group.position.fromArray(position_m);
    group.rotation.y = yaw_deg * Math.PI / 180;
    const orientation = new Group();
    if (this.manifest.parts[part].up_axis === "Z") orientation.rotation.x = -Math.PI / 2;
    const content = scene.clone(true);
    orientation.add(content);
    group.add(orientation);
    const parentNode = parent && this.resolve(parent.instance, parent.node);
    (parentNode || this.root).add(group);
    const namedNodes = new Map();
    const assemblyNodes = new Set([orientation]);
    if (this.manifest.parts[part].type === "model") {
      bindModelNodes(scene, content, parser, namedNodes, assemblyNodes, orientation);
    }
    this.instances.set(name, { group, namedNodes });
    for (const insert of inserts) {
      const target = this.resolve(name, insert.node);
      if (!target) continue;
      const above = insert.where === "above";
      const children = above ? [target] : target.children.filter((child) => assemblyNodes.has(child));
      const translations = insert.translations || {};
      let parent = above ? target.parent : target;
      for (const insertName of insert.names) {
        const inserted = new Group();
        inserted.name = insertName;
        if (Object.hasOwn(insert.rotations, insertName)) {
          inserted.quaternion.fromArray(insert.rotations[insertName]).normalize();
        }
        if (Object.hasOwn(translations, insertName)) inserted.position.fromArray(translations[insertName]);
        parent.add(inserted);
        namedNodes.set(insertName, inserted);
        assemblyNodes.add(inserted);
        parent = inserted;
      }
      for (const child of children) parent.add(child);
    }
  }

  hideNodes(refs) {
    const roots = refs.map(({ instance, node }) => this.resolve(instance, node)).filter(Boolean);
    if (roots.length === 0) return;
    const hidden = new Set();
    for (const root of roots) {
      root.traverse((node) => hidden.add(node));
      root.removeFromParent();
    }
    for (const { namedNodes } of this.instances.values()) {
      for (const [name, node] of namedNodes) if (hidden.has(node)) namedNodes.delete(name);
    }
    // Clones share resources. Dispose only resources exclusive to removed nodes while we still have their roots.
    const retained = treeResources([this.root]);
    for (const resource of treeResources(roots)) if (!retained.has(resource)) resource.dispose();
  }

  // "instance" or "instance:node" (or { instance, node } from the JSON) to the scene node, or null.
  node(target) {
    const [instance, name] = typeof target === "string" ? target.split(":") : [target.instance, target.node];
    const entry = this.instances.get(instance);
    if (!entry) return null;
    return name ? entry.namedNodes.get(name) || null : entry.group;
  }

  resolve(instance, name) {
    const node = this.node({ instance, node: name });
    if (!node) this.missing.push(name ? `${instance}:${name}` : instance);
    return node;
  }

  bind() {
    for (const track of this.manifest.tracks || []) {
      const node = this.resolve(track.instance, track.node);
      if (!node) continue;
      if (!this.animated.has(node)) {
        this.animated.set(node, {
          node, position: node.position.clone(), quaternion: node.quaternion.clone(), visible: node.visible, tracks: [],
        });
      }
      const [type, axis] = track.channel.split("_");
      this.animated.get(node).tracks.push({ type, axis: AXES[axis], keys: track.keys, interp: track.interp || "linear" });
    }
    for (const stage of this.manifest.stages || []) {
      const node = this.resolve(stage.instance, stage.node);
      if (node) this.parts.push(inspectionPart(node, stage));
    }
    const holds = [];
    for (const hold of this.manifest.holds || []) {
      const plate = this.instances.get(hold.plate)?.group;
      if (!plate) this.missing.push(hold.plate);
      const parent = this.resolve(hold.instance, hold.node);
      if (!plate || !parent) continue;
      if (!this.plates.has(hold.plate)) {
        plate.matrixAutoUpdate = false;
        this.plates.set(hold.plate, { group: plate, restParent: plate.parent, holds: [] });
      }
      const entry = { key: this.kind === "loop" ? hold.t : hold.stage, parent, offset: null };
      this.plates.get(hold.plate).holds.push(entry);
      holds.push(entry);
    }
    for (const plate of this.plates.values()) plate.holds.sort((a, b) => a.key - b.key);
    // Offsets (section 2.5): at each hold's time the plate sits where the holds computed so far put it, and the new
    // parent keeps that world pose from then on.
    holds.sort((a, b) => a.key - b.key);
    const plateOf = new Map([...this.plates.values()].flatMap((plate) => plate.holds.map((hold) => [hold, plate])));
    const inverse = new Matrix4();
    for (const hold of holds) {
      if (this.kind === "loop") this.evaluate(hold.key);
      else this.evaluateStage(hold.key, 0);
      this.root.updateMatrixWorld(true);
      hold.offset = inverse.copy(hold.parent.matrixWorld).invert().multiply(plateOf.get(hold).group.matrixWorld).clone();
    }
  }

  // Rest pose: loop at t = 0, stages with every part at rest and every plate at its own position.
  reset() {
    if (this.kind === "loop") this.evaluate(0);
    else this.evaluateStage(-1, 0);
  }

  // A plate under its hold (offset fixed), or under its original parent. Holds whose offset is not yet
  // computed (during build) do not count.
  seat(plate, hold) {
    const { group } = plate;
    const parent = hold ? hold.parent : plate.restParent;
    if (group.parent !== parent) {
      for (let ancestor = parent; ancestor; ancestor = ancestor.parent) {
        if (ancestor !== group) continue;
        if (!(hold || plate).warnedCycle) {
          console.warn(`装配 ${this.manifest.id}：${group.name} 挂接到 ${parent.name} 会形成环路，已跳过`);
          (hold || plate).warnedCycle = true;
        }
        return;
      }
      parent.add(group);
    }
    if (hold) group.matrix.copy(hold.offset);
    else group.matrix.compose(group.position, group.quaternion, group.scale);
    group.matrixWorldNeedsUpdate = true;
  }

  seatPlates(active) {
    const seats = Array.from(this.plates.values(), (plate) => {
      let current = null;
      for (const hold of plate.holds) if (hold.offset && active(hold)) current = hold;
      return { plate, hold: current, previous: plate.group.parent };
    });
    // Remove old links first so a valid handoff between plates cannot look cyclic during reseating.
    for (const { plate, hold, previous } of seats) {
      if (previous !== this.root && previous !== hold?.parent) this.seat(plate, null);
    }
    for (const { plate, hold } of seats) this.seat(plate, hold);
    return seats.some(({ plate, previous }) => plate.group.parent !== previous);
  }

  // Loop playback at `seconds` (taken modulo the period). Every track and hold is set from scratch.
  evaluate(seconds) {
    const remainder = seconds % this.period;
    // Add the period only for negative remainders (adding zero canonicalizes negative zero). A tiny negative
    // remainder plus the period rounds to the period itself: that is t = 0, as in tools/assembly.py.
    let tau = remainder < 0 ? remainder + this.period : remainder + 0;
    if (tau >= this.period) tau = 0;
    for (const { node, position, quaternion, visible, tracks } of this.animated.values()) {
      node.position.copy(position);
      node.quaternion.copy(quaternion);
      node.visible = visible;
      for (const { type, axis, keys, interp } of tracks) {
        const value = sample(keys, interp, tau);
        if (type === "translate") node.position.addScaledVector(axis, value);
        else if (type === "rotate") node.quaternion.multiply(turn.setFromAxisAngle(axis, value));
        else node.visible = value >= .5;
      }
    }
    this.seatPlates((hold) => hold.key <= tau);
  }

  // Staged pose (k, u): stages below k open, stage k a fraction u of the way, the rest at rest (section 2.4).
  evaluateStage(k, u) {
    for (const part of this.parts) {
      const fraction = part.stage < k ? 1 : part.stage === k ? u : 0;
      if (fraction === 1) part.node.position.copy(part.openPosition);
      else part.node.position.lerpVectors(part.position, part.openPosition, fraction);
      part.node.quaternion.slerpQuaternions(part.quaternion, part.openQuaternion, fraction);
    }
    this.seatPlates((hold) => hold.key <= k);
  }

  inspectionParts() {
    return this.parts;
  }

  // Loop tracks and held plates can move independently of their current parents.
  dynamicRoots() {
    const roots = new Set(this.animated.keys());
    for (const { group } of this.plates.values()) roots.add(group);
    return Object.freeze([...roots]);
  }

  advanceStages(updatePart) {
    const open = this.parts.some((part) => part.open);
    // Render the handoff at the exact boundary before moving the next stage.
    if (this.applyStageHolds(this.parts, open)) return true;
    const pending = this.parts.filter((part) => !atPose(part, open));
    const stage = pending.reduce((next, part) => open ? Math.min(next, part.stage) : Math.max(next, part.stage),
      open ? Infinity : -Infinity);
    for (const part of pending) if (part.stage === stage) updatePart(part, false);
    // Check the holds once more after the last part snaps to its target.
    return pending.length > 0;
  }

  // The panel's per-frame rule for stages (section 2.5): the hold of stage s
  // is active while a part of stage >= s is away from rest, or while opening once every part below s is open.
  applyStageHolds(parts, open) {
    return this.seatPlates((hold) => parts.some((part) => part.stage >= hold.key && !atPose(part, false))
      || (open && parts.every((part) => part.stage >= hold.key || atPose(part, true))));
  }

  // World matrix of "instance" or "instance:node" in the assembly frame (panel coordinates), as a copy.
  worldMatrix(target) {
    this.root.updateMatrixWorld(true);
    const node = this.node(target);
    if (!node) return null;
    return new Matrix4().copy(this.root.matrixWorld).invert().multiply(node.matrixWorld);
  }

  dispose() {
    disposeTree(this.root);
  }
}
