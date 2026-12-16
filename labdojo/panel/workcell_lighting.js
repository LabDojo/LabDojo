import {
  AgXToneMapping, Box3, DataTexture, DirectionalLight, EquirectangularReflectionMapping, FloatType, Group,
  HemisphereLight, LinearSRGBColorSpace, Mesh, PCFSoftShadowMap, PlaneGeometry, PMREMGenerator, RGBAFormat,
  ShadowMaterial, Vector3,
} from "three";
import { contactShadowMesh, contactShadowResources } from "./contact_shadows.js";

const NARROW_WIDTH_PX = 768;
const RECEIVER_OFFSET_M = .0015;

const PROFILES = {
  baseline: { studio: false, dynamicShadows: false },
  workcell: {
    studio: true, dynamicShadows: true, framing: "legacy", shadowSize: 1024, casterDiagonal: .025,
    deviceContactOpacity: .29, floorContactOpacity: .40, receiverOpacity: .20, transparentReceiveShadow: true,
  },
  instrument: {
    studio: true, dynamicShadows: true, framing: "tight", shadowSize: 1024, narrowShadowSize: 768,
    texelTarget: .0025, casterDiagonal: .025, deviceContactOpacity: .29, receiverOpacity: .20,
    transparentReceiveShadow: false,
  },
  stages: {
    studio: true, dynamicShadows: true, framing: "tight", shadowSize: 1024, narrowShadowSize: 768,
    texelTarget: .0025, casterDiagonal: .025, deviceContactOpacity: .29, receiverOpacity: .20,
    transparentReceiveShadow: false,
  },
  loop: {
    studio: true, dynamicShadows: false, framing: "tight", shadowSizes: [2048, 1024], excludeTransmission: true,
    narrowTier: 1, maxTier: 2, casterDiagonal: .04, deviceContactOpacity: .29, receiverOpacity: .20,
  },
  overview: {
    studio: true, dynamicShadows: false, framing: "tight", shadowSizes: [2048, 1024], excludeTransmission: true,
    defaultTier: 3, narrowTier: 2, maxTier: 4, casterDiagonal: .025, casterFraction: .002, deviceContactOpacity: .32,
    receiverOpacity: .18, receiverPadding: 2, receiverOffset: .002, deferShadows: true, flatBackground: true,
  },
};

function groundShadowBounds(bounds, direction, groundY = bounds.min.y) {
  const ground = bounds.clone();
  const height = bounds.max.y - groundY;
  if (height <= 0 || direction.y <= 1e-6) return ground;
  const drop = height / direction.y;
  for (const x of [bounds.min.x, bounds.max.x]) {
    for (const z of [bounds.min.z, bounds.max.z]) {
      ground.expandByPoint(new Vector3(x - direction.x * drop, groundY, z - direction.z * drop));
    }
  }
  return ground;
}

function boundsDelta(previous, next) {
  return Math.max(
    Math.abs(previous.min.x - next.min.x), Math.abs(previous.min.y - next.min.y), Math.abs(previous.min.z - next.min.z),
    Math.abs(previous.max.x - next.max.x), Math.abs(previous.max.y - next.max.y), Math.abs(previous.max.z - next.max.z),
  );
}

export function resolveLightingMode(search = globalThis.location?.search) {
  return new URLSearchParams(search).get("lighting") === "baseline" ? "baseline" : "studio";
}

export function resolveLightingTier(search = globalThis.location?.search) {
  const tier = new URLSearchParams(search).get("lightingTier");
  return /^[0-4]$/.test(tier) ? Number(tier) : null;
}

function studioEnvironment(renderer) {
  const width = 128, height = 64;
  const rgba = new Float32Array(width * height * 4);
  const direction = new Vector3();
  const primary = new Vector3(-2, 5, 3).normalize();
  const ceiling = new Vector3(2, 2, -3).normalize();
  for (let row = 0; row < height; row++) {
    const angle = (row + .5) * Math.PI / height;
    for (let col = 0; col < width; col++) {
      const turn = (col + .5) * 2 * Math.PI / width;
      direction.set(Math.cos(turn) * Math.sin(angle), -Math.cos(angle), Math.sin(turn) * Math.sin(angle));
      const floor = .14 + .34 * Math.max(0, direction.y);
      const panel = 2.2 * Math.max(0, direction.dot(primary)) ** 20;
      const rim = .9 * Math.max(0, direction.dot(ceiling)) ** 12;
      const value = floor + panel + rim;
      rgba.set([value, value, value, 1], (row * width + col) * 4);
    }
  }
  const texture = new DataTexture(rgba, width, height, RGBAFormat, FloatType);
  texture.mapping = EquirectangularReflectionMapping;
  texture.colorSpace = LinearSRGBColorSpace;
  texture.needsUpdate = true;
  const generator = new PMREMGenerator(renderer);
  try {
    return generator.fromEquirectangular(texture);
  } finally {
    generator.dispose();
    texture.dispose();
  }
}

export class StageLighting {
  constructor(renderer, scene, mode, tier = resolveLightingTier()) {
    this.renderer = renderer;
    this.scene = scene;
    this.mode = mode;
    this.tier = tier;
    this.profile = PROFILES.baseline;
    this.baseline = {
      toneMapping: renderer.toneMapping, toneMappingExposure: renderer.toneMappingExposure,
      shadows: {
        enabled: renderer.shadowMap.enabled, type: renderer.shadowMap.type,
        autoUpdate: renderer.shadowMap.autoUpdate, needsUpdate: renderer.shadowMap.needsUpdate,
      },
      environment: scene.environment, intensity: scene.environmentIntensity,
    };
    this.environment = mode === "studio" ? studioEnvironment(renderer) : null;
    this.meshes = new Map();
    this.narrow = false;
    this.shadowReady = false;
    this.lastBounds = null;
    this.floor = null;
    this.receiver = null;
    this.group = new Group();
    this.group.name = "stage studio lights";
    const ambient = new HemisphereLight(0xfffdf9, 0xd3d5d9, 1.15);
    this.key = new DirectionalLight(0xfff9ef, 2.55);
    this.fill = new DirectionalLight(0xf4f8ff, .73);
    this.group.add(ambient, this.key, this.key.target, this.fill, this.fill.target);
    this.key.castShadow = true;
    this.studio = {
      toneMapping: AgXToneMapping, toneMappingExposure: 1.53,
      shadows: { enabled: true, type: PCFSoftShadowMap, autoUpdate: false, needsUpdate: false },
      environment: this.environment?.texture, intensity: .50,
    };
  }

  profileFor(kind) {
    if (this.mode !== "studio") return PROFILES.baseline;
    if (kind === "workcell") return PROFILES.workcell;
    if (kind === "instrument") return PROFILES.instrument;
    if (kind === "stages") return PROFILES.stages;
    if (kind === "loop") return PROFILES.loop;
    if (kind === "overview") return PROFILES.overview;
    return PROFILES.baseline;
  }

  get effectiveTier() {
    const { defaultTier = 0, narrowTier = 0, maxTier = 0 } = this.profile;
    return Math.min(maxTier, Math.max(this.tier ?? defaultTier, this.narrow ? narrowTier : 0));
  }

  get pixelRatioLimit() {
    return this.effectiveTier >= 3 ? 1.5 : 2;
  }

  get simplifyTransmission() {
    return this.effectiveTier >= 4;
  }

  usesContactShadows() {
    return !this.profile.studio || !this.key.castShadow || !this.renderer.shadowMap.enabled;
  }

  attach({ kind, model, bounds, support, contactShadows, dynamicRoots = [] }) {
    const profile = this.profileFor(kind);
    if (this.profile !== profile) {
      const { toneMapping, toneMappingExposure, shadows, environment, intensity } =
        profile.studio ? this.studio : this.baseline;
      Object.assign(this.renderer, { toneMapping, toneMappingExposure });
      Object.assign(this.renderer.shadowMap, shadows);
      this.scene.environment = environment;
      this.scene.environmentIntensity = intensity;
      this.renderer.domElement.classList.toggle("studio-lighting", profile.studio && !profile.flatBackground);
      this.profile = profile;
    }
    if (!profile.studio) return;
    this.narrow = Boolean(this.renderer.domElement?.clientWidth > 0
      && this.renderer.domElement.clientWidth < NARROW_WIDTH_PX);
    this.shadowReady = !profile.deferShadows;
    this.lastBounds = bounds.clone();
    const groundBounds = this.fitShadow(bounds, profile, { allowResize: true });
    if (contactShadows?.children.length) contactShadows.children[0].material.opacity = profile.deviceContactOpacity;
    if (support) {
      const floorBounds = new Box3().setFromObject(support);
      const direction = this.key.position.clone().sub(this.key.target.position).normalize();
      const floorProjection = groundShadowBounds(floorBounds, direction, floorBounds.min.y - RECEIVER_OFFSET_M);
      this.mountReceiver(floorBounds, floorProjection, profile);
      this.mountFloor(floorBounds, profile);
    } else if (profile.receiverOpacity && groundBounds) {
      this.mountReceiver(bounds, groundBounds, profile);
    }
    this.scene.add(this.group);
    this.applyShadowTier();
    if (!this.shadowReady) return;
    for (const root of dynamicRoots) this.mark(root, false);
    this.mark(model, true);
    this.invalidate();
  }

  finishOverview(roots) {
    if (!this.profile.deferShadows || this.shadowReady || !this.group.parent) return;
    for (const root of roots) this.mark(root, true);
    this.shadowReady = true;
    this.applyShadowTier();
    this.invalidate();
  }

  applyShadowTier() {
    const enabled = this.shadowReady && this.effectiveTier < 2;
    this.renderer.shadowMap.enabled = this.key.castShadow = enabled;
    if (this.receiver) this.receiver.visible = enabled;
    if (this.floor) this.floor.visible = this.usesContactShadows();
    if (!enabled) {
      this.renderer.shadowMap.needsUpdate = false;
      this.key.shadow.map?.dispose();
      this.key.shadow.map = null;
    }
  }

  fitShadow(bounds, profile, { allowResize = true } = {}) {
    if (!bounds || bounds.isEmpty()) return null;
    const center = bounds.getCenter(new Vector3());
    const radius = bounds.getSize(new Vector3()).length() / 2 + .10;
    const direction = new Vector3(-2, 5, 3).normalize();
    this.key.target.position.copy(center);
    this.key.position.copy(center).addScaledVector(new Vector3(-2, 5, 3).normalize(), radius * 3);
    this.fill.position.copy(center).add(new Vector3(3, 3, -4));
    this.fill.target.position.copy(center);
    const shadow = this.key.shadow;
    if (profile.framing !== "tight") {
      if (shadow.mapSize.x !== profile.shadowSize || shadow.mapSize.y !== profile.shadowSize) {
        shadow.map?.dispose();
        shadow.map = null;
        shadow.mapSize.setScalar(profile.shadowSize);
      }
      shadow.bias = -.00024;
      shadow.normalBias = .006;
      // The 4 cm workcell slab projects only along the light axis and stays within this depth range.
      Object.assign(shadow.camera, { left: -radius, right: radius, bottom: -radius, top: radius,
        near: .02, far: radius * 5 });
      shadow.camera.updateProjectionMatrix();
      return null;
    }
    const groundBounds = groundShadowBounds(bounds, direction);
    const camera = shadow.camera;
    camera.position.copy(this.key.position);
    camera.up.set(0, 1, 0);
    camera.lookAt(center);
    camera.updateMatrixWorld(true);
    const viewMatrix = camera.matrixWorldInverse;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    let minDepth = Infinity, maxDepth = -Infinity;
    const corner = new Vector3();
    const include = (x, y, z) => {
      corner.set(x, y, z).applyMatrix4(viewMatrix);
      minX = Math.min(minX, corner.x);
      maxX = Math.max(maxX, corner.x);
      minY = Math.min(minY, corner.y);
      maxY = Math.max(maxY, corner.y);
      const depth = -corner.z;
      minDepth = Math.min(minDepth, depth);
      maxDepth = Math.max(maxDepth, depth);
    };
    // Large scenes fit the model corners and the actual ground projections in light space.
    const fitBounds = profile.shadowSizes ? bounds : groundBounds;
    const drop = (bounds.max.y - bounds.min.y) / direction.y;
    for (let mask = 0; mask < 8; mask++) {
      const x = mask & 1 ? fitBounds.max.x : fitBounds.min.x;
      const y = mask & 2 ? fitBounds.max.y : fitBounds.min.y;
      const z = mask & 4 ? fitBounds.max.z : fitBounds.min.z;
      include(x, y, z);
      if (profile.shadowSizes && (mask & 2)) include(x - direction.x * drop, bounds.min.y, z - direction.z * drop);
    }
    const rawSpan = Math.max(maxX - minX, maxY - minY, .01);
    const cap = this.narrow ? profile.narrowShadowSize : profile.shadowSize;
    const desiredSize = profile.shadowSizes?.[Math.min(this.effectiveTier, 1)]
      ?? Math.max(768, Math.min(cap, Math.ceil(rawSpan / profile.texelTarget / 256) * 256));
    const mapSize = allowResize ? desiredSize : (shadow.mapSize.x || desiredSize);
    if (allowResize && (shadow.mapSize.x !== mapSize || shadow.mapSize.y !== mapSize)) {
      shadow.map?.dispose();
      shadow.map = null;
      shadow.mapSize.setScalar(mapSize);
    }
    const margin = Math.max(2 * rawSpan / mapSize, .03 * radius);
    const left = minX - margin, right = maxX + margin;
    const bottom = minY - margin, top = maxY + margin;
    const near = Math.max(.02, minDepth - .05 * radius);
    const far = Math.max(near + .1, maxDepth + .05 * radius);
    const texel = Math.max(right - left, top - bottom) / mapSize;
    shadow.normalBias = Math.max(.004, Math.min(.02, .75 * texel));
    shadow.bias = -.0012 / (far - near);
    Object.assign(camera, { left, right, bottom, top, near, far });
    camera.updateProjectionMatrix();
    return groundBounds;
  }

  refit(bounds) {
    if (!this.group.parent || !this.profile.studio || !bounds || bounds.isEmpty()) return;
    const allowResize = !this.lastBounds || boundsDelta(this.lastBounds, bounds) > .01;
    this.lastBounds = bounds.clone();
    const groundBounds = this.fitShadow(bounds, this.profile, { allowResize });
    if (this.receiver && groundBounds) this.positionReceiver(bounds, groundBounds);
    this.invalidate();
  }

  retier(width) {
    const narrow = Boolean(width > 0 && width < NARROW_WIDTH_PX);
    if (narrow === this.narrow) return;
    const previousTier = this.effectiveTier;
    this.narrow = narrow;
    if (!this.group.parent || this.profile.framing !== "tight" || !this.lastBounds) return;
    if (this.profile.shadowSizes && previousTier === this.effectiveTier) return;
    this.fitShadow(this.lastBounds, this.profile, { allowResize: true });
    this.applyShadowTier();
    this.invalidate();
  }

  mountFloor(floorBounds, profile) {
    const floorCenter = floorBounds.getCenter(new Vector3());
    const floorSize = floorBounds.getSize(new Vector3());
    const floor = contactShadowMesh(contactShadowResources());
    floor.material.color.setHex(0x51493f);
    floor.material.opacity = profile.floorContactOpacity;
    floor.position.set(floorCenter.x + .045, floorBounds.min.y - .002, floorCenter.z - .035);
    floor.scale.set(floorSize.x + .34, floorSize.z + .34, 1);
    this.floor = floor;
    this.group.add(floor);
  }

  mountReceiver(bounds, groundBounds, profile) {
    const material = new ShadowMaterial({ opacity: profile.receiverOpacity, transparent: true, depthWrite: false });
    const receiver = new Mesh(new PlaneGeometry(1, 1), material);
    receiver.name = "stage shadow receiver";
    receiver.rotation.x = -Math.PI / 2;
    receiver.receiveShadow = true;
    receiver.castShadow = false;
    receiver.raycast = () => {};
    this.positionReceiver(bounds, groundBounds, receiver);
    this.receiver = receiver;
    this.group.add(receiver);
  }

  positionReceiver(bounds, groundBounds, receiver = this.receiver) {
    if (!receiver || !groundBounds) return;
    const center = groundBounds.getCenter(new Vector3());
    const size = groundBounds.getSize(new Vector3());
    receiver.position.set(center.x, bounds.min.y - RECEIVER_OFFSET_M, center.z);
    receiver.scale.set(Math.max(size.x, .05) * 1.2, Math.max(size.z, .05) * 1.2, 1);
    if (this.profile.receiverPadding) {
      receiver.position.y = bounds.min.y - this.profile.receiverOffset;
      receiver.scale.set(size.x + 2 * this.profile.receiverPadding, size.z + 2 * this.profile.receiverPadding, 1);
    }
  }

  mark(root, casts) {
    if (!this.group.parent) return;
    if (casts) root?.updateWorldMatrix?.(true, true);
    const { casterDiagonal, casterFraction, excludeTransmission } = this.profile;
    const minimumDiagonal = casterFraction
      ? Math.max(casterDiagonal, casterFraction * this.lastBounds.getSize(new Vector3()).length()) : casterDiagonal;
    root?.traverse((node) => {
      if (!node.isMesh || this.meshes.has(node)) return;
      this.meshes.set(node, [node.castShadow, node.receiveShadow]);
      const materials = Array.isArray(node.material) ? node.material : [node.material];
      const opaque = materials.some((material) => !material.transparent
        && (!excludeTransmission || !(material.transmission > 0)));
      node.receiveShadow = this.profile.transparentReceiveShadow ? true : opaque;
      if (!casts) {
        node.castShadow = false;
        return;
      }
      if (!node.geometry.boundingBox) node.geometry.computeBoundingBox();
      const bounds = node.matrixWorld
        ? node.geometry.boundingBox.clone().applyMatrix4(node.matrixWorld)
        : node.geometry.boundingBox;
      const diagonal = bounds.getSize(new Vector3()).length();
      node.castShadow = diagonal >= minimumDiagonal && opaque;
    });
  }

  invalidate() {
    if (this.group.parent && this.renderer.shadowMap.enabled) this.renderer.shadowMap.needsUpdate = true;
  }

  detach() {
    this.group.removeFromParent();
    for (const [node, [casts, receives]] of this.meshes) {
      node.castShadow = casts;
      node.receiveShadow = receives;
    }
    this.meshes.clear();
    if (this.floor) {
      this.floor.removeFromParent();
      this.floor.material.map.dispose();
      this.floor.material.dispose();
      this.floor.geometry.dispose();
      this.floor = null;
    }
    if (this.receiver) {
      this.receiver.removeFromParent();
      this.receiver.material.dispose();
      this.receiver.geometry.dispose();
      this.receiver = null;
    }
    this.lastBounds = null;
  }

  unmark(root) {
    root?.traverse((node) => this.meshes.delete(node));
  }
}
