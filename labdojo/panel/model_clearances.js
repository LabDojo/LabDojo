// Apply per-instrument display corrections exactly once to the freshly decoded
// scene, after mounting preview plates and before binding joints or cloning it.
// No animation state or transforms are shared between loaded instances.
import * as THREE from "three";
import { deckClearances } from "./deck_clearances.js";
import { fitBushing, cutHingeRelief } from "./hinge_geometry.js";

const fitters = new Map(deckClearances);
// These state-driven variants reuse the corresponding inspection geometry.
// Keep their additional controls while applying the same fit to shared parts.
const sharedFits = new Map([
  ["azenta_intellixcap_s1_ops.glb", "azenta_intellixcap_s1.glb"],
  ["agilent_1290infinity_valve.glb", "agilent_1290infinity.glb"],
  ["agilent_hs8697_hood.glb", "agilent_hs8697_racks.glb"],
  ["shimadzu_icpms2030_plasma.glb", "shimadzu_icpms2030.glb"],
  ["thermo_orbitrapexploris_status.glb", "thermo_orbitrapexploris_vanquish.glb"],
  ["bd_facsariaiii_ops.glb", "bd_facsariaiii_plate_loader.glb"],
  ["biotage_selekt_valve.glb", "biotage_selekt.glb"],
  ["protein_sec_ops.glb", "protein_sec.glb"],
]);

export function withModelClearances(modelKey, loading) {
  const key = sharedFits.get(modelKey) || modelKey;
  const adjust = fitters.get(key);
  if (!adjust) return loading;
  return loading.then(gltf => {
    const model = gltf.scene;
    if (!model?.isObject3D || !model.children.length) return gltf;
    model.updateMatrixWorld(true);
    const nodes = new Map();
    model.traverse(n => {
      if (n.name && !nodes.has(n.name)) nodes.set(n.name, n);
    });
    const get = name => {
      const n = nodes.get(name);
      if (!n) throw new Error(key + " missing panel part " + name);
      return n;
    };
    adjust(fittings(key, get));
    if (modelKey !== key) fitters.get(modelKey)?.(fittings(modelKey, get));
    model.updateMatrixWorld(true);
    return gltf;
  });
}

// glTF may store normalized integer or interleaved coordinates. Editing
// those directly would wrap shifted vertices or truncate unchanged ones.
function editableGeometry(source) {
  const geometry = source.clone();
  for (const name of ["position", "normal"]) {
    const attr = source.getAttribute(name);
    if (!attr || (!attr.isInterleavedBufferAttribute && attr.array instanceof Float32Array)) continue;
    const data = new Float32Array(3 * attr.count);
    for (let i = 0; i < attr.count; ++i) {
      data[i * 3] = attr.getX(i);
      data[i * 3 + 1] = attr.getY(i);
      data[i * 3 + 2] = attr.getZ(i);
    }
    geometry.setAttribute(name, new THREE.BufferAttribute(data, 3));
  }
  return geometry;
}

// All fit limits and offsets are in mm. Trim one axis around the opposite
// edge so the fixed mounting face stays registered to its neighbours.
function fittings(key, get) {
  const part = suffix => get(key.slice(0, -4) + "__" + suffix);
  const { Vector3, Matrix3 } = THREE;
  const move = (name, x = 0, y = 0, z = 0) => {
    const n = get(name);
    const p = n.getWorldPosition(new THREE.Vector3()).add(new THREE.Vector3(x, y, z).multiplyScalar(.001));
    n.position.copy(n.parent.worldToLocal(p));
    n.updateMatrixWorld(true);
  };
  const fit = (name, axis, min, max) => {
    const n = get(name), box = new THREE.Box3().setFromObject(n, true);
    const lo = box.min[axis] * 1000, hi = box.max[axis] * 1000;
    const a = min ?? lo, b = max ?? hi;
    const local = new THREE.Vector3();
    local[axis] = 1;
    local.applyQuaternion(n.getWorldQuaternion(new THREE.Quaternion()).invert());
    const ax = ['x', 'y', 'z'].find(a => Math.abs(local[a]) > .999);
    if (!(hi > lo && b > a)) throw new Error("Invalid panel span for " + name);
    if (!ax) {
      // A tilted waste chute cannot be resized along a rest-frame axis
      // by decomposing the result into rotation and scale. Transform its
      // vertices in the frame instead, without moving its pivot.
      const span = (b - a) / (hi - lo);
      const transform = new THREE.Matrix4();
      const scale = new THREE.Vector3(1, 1, 1), offset = new THREE.Vector3();
      scale[axis] = span;
      offset[axis] = (a - span * lo) / 1000;
      transform.makeScale(...scale).setPosition(offset);
      n.traverse(mesh => {
        if (!mesh.isMesh) return;
        const local = mesh.matrixWorld.clone().invert().multiply(transform).multiply(mesh.matrixWorld);
        mesh.geometry = editableGeometry(mesh.geometry).applyMatrix4(local);
      });
      return;
    }
    n.scale[ax] *= (b - a) / (hi - lo);
    n.updateMatrixWorld(true);
    const delta = a - new THREE.Box3().setFromObject(n, true).min[axis] * 1000;
    move(name, ...['x', 'y', 'z'].map(k => k === axis ? delta : 0));
  };
  function surface(name, change) {
    const part = get(name);
    const inverse = part.matrixWorld.clone().invert();
    const geometry = editableGeometry(part.geometry);
    const position = geometry.getAttribute('position');
    const normal = geometry.getAttribute('normal');
    const basis = new Matrix3().getNormalMatrix(part.matrixWorld);
    const local = new Matrix3().getNormalMatrix(inverse);
    const derivative = new Matrix3();
    const n = new Vector3();
    const p = new Vector3();
    for (let i = 0; i < position.count; ++i) {
      p.fromBufferAttribute(position, i).applyMatrix4(part.matrixWorld).multiplyScalar(1000);
      const before = p.clone();
      change(p);
      // Transform the original smooth bevel normals by the local slope.
      if (normal && !p.equals(before)) {
        for (let k = 0; k < 3; ++k) {
          const q = before.clone();
          q.setComponent(k, q.getComponent(k) + .001);
          change(q);
          q.sub(p).multiplyScalar(1000).toArray(derivative.elements, k * 3);
        }
        n.fromBufferAttribute(normal, i).applyMatrix3(basis)
          .applyMatrix3(derivative.invert().transpose()).applyNormalMatrix(local);
        normal.setXYZ(i, n.x, n.y, n.z);
      }
      p.multiplyScalar(.001).applyMatrix4(inverse);
      position.setXYZ(i, p.x, p.y, p.z);
    }
    geometry.computeBoundingBox();
    geometry.computeBoundingSphere();
    part.geometry = geometry;
  }
  function remap(name, axis, from, to, low, high) {
    surface(name, p => { p[axis] = low + (p[axis] - from) * (high - low) / (to - from); });
  }
  // Preserve the local origin, indices and UVs when reshaping a single mesh.
  function localSurface(node, modify) {
    const geometry = editableGeometry(node.geometry);
    const positions = geometry.attributes.position;
    const point = new THREE.Vector3();
    for (let i = 0; i < positions.count; i++) {
      point.fromBufferAttribute(positions, i).multiplyScalar(1000);
      modify(point, i);
      positions.setXYZ(i, point.x / 1000, point.y / 1000, point.z / 1000);
    }
    geometry.computeBoundingBox();
    geometry.computeBoundingSphere();
    node.geometry = geometry;
  }
  // 在模型原始坐标系内调整独立部件，锚点和移动量以毫米计。
  function trim(name, axis, scale, anchor = 0, shift = 0) {
    const n = get(name);
    const center = n.matrixWorld.elements[12 + "xyz".indexOf(axis)] * 1000;
    n.position[axis] += ((center - anchor) * (scale - 1) + shift) * .001;
    n.scale[axis] *= scale;
  }
  return { get, key, part, move, fit, surface, remap, localSurface, trim, editableGeometry };
}

fitters.set("agilent_hs8697_hood.glb", ({ fit, get }) => {
  // 在原始 Z 朝上坐标系中修整罩板。转轴、炉口、导轨和管线保持原位。
  const base = get("LowerCabinet");
  const sill = base.clone(false);
  const bracket = base.clone(false);
  fit("HoodOuter", "x", -201.5, null);
  for (const name of ["HoodOuter", "HoodFront"]) fit(name, "z", 398.5, null);
  for (const name of ["HoodFront", "HoodRear", "ShutterRecessHeader"]) fit(name, "x", null, -74);
  // 后罩在固定炉口上方通过，凹槽左侧翻边留在动罩上。
  fit("HoodRear", "z", 445, null);
  fit("ShutterRecessBase", "x", null, -109.5);
  // 静止下槛承托炉口，外侧支架在管接头下方接到台面。
  sill.name = "OvenSeatSill";
  sill.position.set(-.09175, .4195, -.1845);
  sill.scale.set(34.5 / 460, 43 / 394, 211 / 634);
  bracket.name = "TransferFerruleBracket";
  bracket.position.set(-.22475, .530, .086);
  bracket.scale.set(10 / 460, 264 / 394, 16 / 634);
  get("hs8697_root").add(sill, bracket);
  // 固定柱从柜顶接到原铰轴。带孔耳板随罩旋转，左耳贴侧壁，右耳贴后壁。
  const root = get("hs8697_root"), hood = get("OvenHood");
  const steel = get("TrayGantryBeam").material;
  const dark = get("TrayTowerGuide").material;
  function hingePart(parent, name, shape, x, width, material) {
    const geometry = new THREE.ExtrudeGeometry(shape, {
      depth: width, curveSegments: 24, bevelEnabled: false,
    }).rotateY(Math.PI / 2);
    const mesh = new THREE.Mesh(geometry, material);
    mesh.name = "OvenHinge" + name;
    mesh.scale.setScalar(.001);
    mesh.position.set(x * .001, .7395, -.298);
    parent.add(mesh);
  }
  for (const [side, x, reach] of [["Left", -222.5, 28], ["Right", -111, 8]]) {
    const post = new THREE.Shape();
    post.moveTo(-7, -341.5);
    post.lineTo(-7, 0);
    post.absarc(0, 0, 7, Math.PI, Math.PI / 2, true);
    post.lineTo(17, 7);
    post.lineTo(17, -341.5);
    post.closePath();
    hingePart(root, side + "Post", post, x, 14, steel);
    const pin = new THREE.Shape();
    pin.absarc(0, 0, 4, 0, Math.PI * 2);
    hingePart(root, side + "Pin", pin, x + 14, 7, dark);
    const lug = new THREE.Shape();
    lug.absarc(0, 0, 8, 0, Math.PI);
    lug.lineTo(-reach, -12);
    lug.lineTo(-reach, -36);
    lug.lineTo(8, -36);
    lug.closePath();
    const bore = new THREE.Path();
    bore.absarc(0, 0, 4.2, 0, Math.PI * 2);
    lug.holes.push(bore);
    hingePart(hood, side + "Lug", lug, x + 14.5, 6.5, dark);
  }
});

fitters.set("agilent_1290infinity_valve.glb", ({ get }) => {
  // 旋钮轴心低于泵盖中心 2 mm，仅为派生版实心盖开通孔。原外径 54 mm、厚 10 mm。
  const cap = get("agilent_1290infinity__pump_cap_0");
  const disk = new THREE.Shape();
  disk.absarc(0, 0, 27, 0, Math.PI * 2, false);
  const bore = new THREE.Path();
  bore.absarc(0, -2, 8.3, 0, Math.PI * 2, true);
  disk.holes.push(bore);
  cap.geometry = new THREE.ExtrudeGeometry(disk, {
    depth: 10, curveSegments: 24, bevelEnabled: false,
  }).rotateX(Math.PI / 2).translate(-90, -177, 95).scale(.001, .001, .001);
});

fitters.set("metrohm_899_885_shield.glb", ({ get, fit }) => {
  // 罩片上沿和铰轴不动，下沿高于两侧支座顶面 0.5 mm。
  for (const side of ["Left", "Right"]) fit("KF885_Shield" + side, "z", 206.5);
  // 警示牌和字样整体移至铰轴上方，避开导轨与罩边的完整翻转范围。
  for (const name of ["KF885_WarningPlate", "KF885_WarningText"]) get(name).position.y += .023;
});

fitters.set("agilent_1290infinity.glb", ({ part }) => {
  // 门边避让底板和侧板，上方固定抽屉面板保留 1 mm 分缝。
  const door = part("sampler_door");
  door.position.z += .002;
  door.position.y -= .002;
  part("hotel_front_0").position.z += .006;
  part("hotel_grip_0").position.z += .006;
  // 下翻盖与固定灯条、侧壁分离，开关移到固定饰板。
  const cover = part("column_cover");
  cover.scale.z *= 100 / 113;
  cover.position.y -= .003;
  const rocker = part("column_power_rocker");
  rocker.position.z += .108;
  rocker.position.y -= .0005;
});

fitters.set("agilent_5400.glb", ({ part }) => {
  // 导轨后端固定，前端退到抽面后 1 mm。
  for (const type of ["1", "b", "m", "s", "w"]) {
    for (const side of ["Left", "Right"]) {
      const rail = part("housingFixed_" + type + "_" + side + "_Runner");
      rail.scale.z *= 366 / 381;
      rail.position.z -= .0075;
    }
  }
  for (const x of [116, -116])
    part("housingHood_Hinge_" + x).position.y -= .0045;
  const skin = part("access_doorWraparound_Skin");
  skin.scale.y *= 420 / 424;
  skin.position.y += .0005;
});

fitters.set("agilent_gc8890b.glb", ({ get }) => {
  // 两根轴套与箱门枢轴同心，轴侧让出侧板厚度。
  for (const suffix of ["", "001"]) {
    const pin = get("GC7890B__oven_door__hinge" + suffix);
    pin.position.y = 0;
    pin.scale.x *= .5625;
    pin.scale.y *= .5625;
  }
  // 固定后顶板与上盖分缝，顶盖枢轴抬至后顶板上缘。
  const cover = get("GC7890B__detector_cover");
  cover.position.z += .011;
  cover.position.y -= .016;
  for (const child of cover.children) {
    child.position.z -= .009;
    child.position.y += .016;
  }
  const lid = get("GC7890B__detector_cover__top_cover");
  for (const plate of [lid, get("GC7890B__detector_cover__right_lip")]) {
    plate.scale.y *= 286 / 298;
    plate.position.y -= .006;
  }
  lid.scale.x *= 195 / 201;
  lid.position.x += .002;
  // 保持排气管下端在集电器上，上端低于顶盖。
  const stack = get("GC7890B__exhaust__PTFE_chimney");
  const cut = .00454;
  stack.scale.z *= 1 - cut / .0107982;
  stack.position.z -= cut / 2;
  get("GC7890B__exhaust__exhaust_dark_opening").position.z -= cut;
});

fitters.set("agilent_hplc1260.glb", ({ get, fit }) => {
  // 24 个座垫共用同一网格。保留下缘并使座面贴合瓶底。
  fit("Cube024_1", "y", null, 235.5);
  const trim = get("Cube017_2");
  trim.scale.y *= 18 / 22;
  trim.position.y += .389 * (1 - 18 / 22);
  // 保留管路两端，在门扇右侧走线，两段在 329 mm 高度相接。
  for (const name of ["capillary", "capillary_1"]) {
    const tube = get(name);
    tube.geometry = editableGeometry(tube.geometry);
    const p = tube.geometry.attributes.position;
    for (let i = 0; i < p.count; i++) {
      const y = p.getY(i);
      if (y > .16 && y < .44)
        p.setX(i, p.getX(i) + .013);
    }
    p.needsUpdate = true;
    tube.geometry.computeVertexNormals();
    tube.geometry.computeBoundingBox();
    tube.geometry.computeBoundingSphere();
  }
});

fitters.set("agilent_hs8697_racks.glb", ({ get, fit }) => {
  // 塔架外缘固定，内缘与停放夹头保留 1 mm 间隙。
  fit("TrayTower", "x", 160.5, null);
  // 后卡扣退至托架后缘，卡扣下端贴在固定支撑上。
  for (const name of ["RackMountingClip", "RackMountingClip_1"]) {
    const clip = get(name);
    clip.position.z -= .002;
    clip.position.y -= .006;
  }
});

fitters.set("shimadzu_icpms2030.glb", ({ part }) => {
  // 盖板与内翻边的后端收至铰链套外缘，保持转轴、前缘及套筒位置。
  for (const name of ["plasma_cover", "hood_side_rims"]) {
    const mesh = part(name);
    mesh.geometry = editableGeometry(mesh.geometry);
    const g = mesh.geometry;
    // 两件共用前缘基准以保持贴合，仅收薄翻边最后一圈。
    g.translate(0, .248, 0).scale(1, 242.5 / 253, 1).translate(0, -.248, 0);
    if (name === "hood_side_rims") {
      const p = g.attributes.position;
      for (let i = 0; i < p.count; i++) {
        if (p.getY(i) > -.005)
          p.setY(i, -.005);
      }
      p.needsUpdate = true;
      g.computeVertexNormals();
      g.computeBoundingBox();
      g.computeBoundingSphere();
    }
  }
});

fitters.set("thermo_dionexintegrion.glb", ({ part }) => {
  for (const side of ["left_shell", "right_shell"]) {
    const shell = part(side);
    shell.scale.y *= 530 / 540;
    shell.position.y += .273 * (1 - 530 / 540);
  }
  const door = part("main_door");
  // 将进样口所在的横档留在机壳上，保留接口、流路及灯带的固定位置。
  const sill = door.clone(false);
  sill.name = "thermo_dionexintegrion__port_sill";
  // 横档和状态条的背面都与侧板前缘相接，避免埋入两侧壳体。
  sill.scale.set(291 / 286, 4 / 12, 22 / 414);
  sill.position.set(.1455, -.259, .4295);
  door.parent.add(sill);
  door.geometry = editableGeometry(door.geometry).scale(1, 1, 385.5 / 414);
  const gasket = part("door_gasket");
  // 密封条前面贴门背，后面离侧板 0.5 mm。
  gasket.scale.y *= 6.5 / 8;
  gasket.position.y += .006 - .009 * (6.5 / 8);
  gasket.scale.z *= 371 / 400;
  const strip = part("status_strip");
  strip.scale.y *= 20 / 12;
  strip.position.y += .277 * (20 / 12 - 1);
});

fitters.set("thermo_orbitrapexploris_vanquish.glb", ({ get }) => {
  // 定位片沿各自扇区的径向外移，避开对角瓶位。底面贴合扇区座。
  for (const segment of "ABCD") {
    const axis = segment === "A" || segment === "C" ? "x" : "z";
    for (const suffix of ["", "_1"]) {
      const stop = get("Segment" + segment + "Locator" + suffix);
      stop.position[axis] += Math.sign(stop.position[axis]) * .015;
      stop.position.y += .001;
      stop.scale.y *= 3 / 5;
    }
  }
  // 对角瓶底高于转盘 2 mm。独立圆垫随转盘转动，瓶体和机架不作偏移。
  const disc = get("CarouselDisc");
  for (const segment of "ABCD") {
    for (let i = 1; i <= 3; i++) {
      const vial = get("Holder" + segment + "Vial" + i);
      const pad = disc.clone(false);
      pad.name = "DiagonalSeat" + segment + i;
      pad.position.set(vial.position.x, .007, vial.position.z);
      pad.scale.set(10 / 172, 2 / 6, 10 / 172);
      disc.parent.add(pad);
    }
  }
  // 调整左侧板前端至轴套后，门框回转至 100 度也不碰上下板。
  const side = get("SamplerSide");
  side.scale.z *= 605 / 610;
  side.position.z -= .0025;
  const frame = get("SamplerDoorFrame");
  frame.scale.x *= 286.5 / 289;
  frame.position.x += .00125;
  // 面板、嵌件、手柄和指示灯一同前移，保留与上下板的闭合间隙。
  for (const name of ["SamplerDoorFrame", "SamplerDoorInset", "SamplerDoorGrip", "SamplerStatusLight"]) {
    get(name).position.z += .00025;
  }
});

fitters.set("plate_hotel.glb", ({ get, remap }) => {
  for (const [side, z] of [['Neg', -106], ['Pos', -74]]) {
    fitBushing(get('CarriageBearingTop' + side), 64, 215, z, 6.8, 6.8, 12, 4.82);
    fitBushing(get('CarriageBearingBot' + side), 64, 167, z, 6.8, 6.8, 12, 4.82);
  }
  // Flush mounting faces, without shifting any guide or bore centre.
  fitBushing(get('CarriageNut'), 72, 191, -90, 14.8, 4.8, 16, 4.32);
  remap('CarriageBody', 'x', 53, 59, 53, 57);
  remap('CarriageCableBracket', 'x', 50, 55, 50, 53);
});

fitters.set("plate_peeler.glb", ({ get, surface, remap }) => {
  // The state-driven reels rotate inside a fixed tape path. Terminate the
  // spindle at the guide and run the film between, not through, the flanges.
  remap("SupplySpindle", "z", -48.5, 34.5, -39.5, 34.5);
  surface("TapeToAdhesionHead", p => {
    if (p.y > 203) {
      // Tangent from the first guide at (-47, 169) to the 63 mm supply roll.
      p.x = -41.17808;
      p.y = 246.26646;
    }
  });
  surface("TapeToCollectionReel", p => {
    if (p.x > -40) p.z = p.z < 50 ? 25 : 77;
    if (p.x > 50) p.y = 154; // Tangent to the 28 mm take-up hub.
  });
  // Snapping strip edges to a tangent is not an invertible deformation.
  // Derive the normals from the new facets instead of their old gradients.
  for (const strip of ["TapeToAdhesionHead", "TapeToCollectionReel"]) {
    get(strip).geometry.computeVertexNormals();
  }
  remap('RearHousing', 'y', 50, 372, 50, 370.2);
  remap('LeftRearCorner', 'y', 51.5, 372.5, 51.5, 370.2);
  for (const hinge of ['CoverHinge', 'CoverHinge_1'])
    remap(hinge, 'y', 360.5, 370.5, 360.5, 370.15);
  // Recess the fixed roof along its diagonal. Keep the opposite corner fixed.
  surface('WhiteUpperShell', p => {
    p.z -= 3.5 * (1 + (p.z + 85 - p.x * 454 / 362) / 454);
  });
  remap('VioletFrontWindow', 'x', -154, 181, -154, 177);
});

fitters.set("rgb_imager.glb", ({ get, remap }) => {
  // Keep the 24 mm spindle engaged throughout the 8 mm focus stroke. The
  // original solid index wheel needs a bore, with the same rim and bevels.
  remap("TurretSpindle", "y", 130, 143, 131, 151);
  const wheel = get("TurretIndexWheel");
  const profile = [
    [12.25, -4], [43.795, -4], [44.398, -3.839], [44.839, -3.4], [45, -2.8],
    [45, 2.8], [44.839, 3.4], [44.398, 3.839], [43.795, 4], [12.25, 4], [12.25, -4],
  ];
  wheel.geometry = new THREE.LatheGeometry(profile.map(p => new THREE.Vector2(...p)), 36)
    .translate(66, 145, 160).scale(.001, .001, .001).applyMatrix4(wheel.matrixWorld.clone().invert());
  for (const name of ['StageSlideBearing', 'StageSlideBearing001'])
    remap(name, 'y', 304.35, 307.65, 304.5, 307.65);
  remap('HolderLocationPin', 'y', 302.85, 305.35, 303.55, 305.35);
  remap('ClampOpenLockPin', 'y', 312.8, 317.6, 313.75, 317.6);
  remap('ClampPivotPin', 'y', 313.05, 317.55, 313.7, 317.55);
});

fitters.set("microvolume_uv.glb", ({ surface }) => {
  // The pin radius is 11 mm. End the rear arm at its tangent, leaving the pedestal in place.
  surface('ArmShell', p => { if (p.z < 12)
    p.z = 8.03 + (p.z + 2) * 3.97 / 14; });
});

fitters.set("mt_quantos_q2.glb", ({ surface, remap }) => {
  for (const sign of ['', '-']) {
    const k = sign ? -1 : 1;
    remap('quantos__draft_cover__pivot_axle_' + sign + '01025', 'x', k * 97.003, k * 114.003, k * 97.003, k * 108.47);
  }
  remap('quantos__draft_door__top_bar', 'x', -113.5, 113.5, -106.97, 106.97);
  // This asset is still Z-up before the view mounts it. Lift the vial onto the grid.
  for (const name of ['vial_bottom', 'vial_wall', 'vial_rim']) {
    surface('quantos__sample_container__' + name, p => { p.z += 1.5; });
  }
});

// Both versions carry the spindle on the same fixed seat. The inspection
// version has three radial jaws, the state-driven and base versions two.
function seatDrive({ remap }) {
  remap("intellixcap_s1__gripper__fixed_drive_boss", "y", 195, 207, 201.5, 207);
}

fitters.set("azenta_intellixcap_s1_inspection.glb", seatDrive);
fitters.set("azenta_intellixcap_s1.glb", fittings => {
  seatDrive(fittings);
  const { move, remap } = fittings;
  for (const side of ["left", "right"]) {
    const jaw = "intellixcap_s1__jaw_" + side + "__";
    // Slide below the rotary plate, with pads and screw on the lower face.
    remap(jaw + "jaw_carrier", "y", 181.5, 200.5, 181.5, 196.5);
    for (const pad of ["grip_pad", "grip_pad001"]) remap(jaw + pad, "y", 175, 197, 175, 181.5);
    move(jaw + "witness_screw", 0, -21.5, 10);
  }
});

fitters.set("qubit_flex.glb", ({ surface, remap }) => {
  const body = 'qubit_flex__body', lid = 'qubit_flex__lid';
  remap(lid + 'Lid_Shell', 'z', -123.5, -73.5, -121.6, -73.5);
  surface(body + 'Chamber_Surround', p => {
    if (p.z < -108)
      p.z = -108 + (p.z + 108) * .53;
  });
  remap(body + 'Chamber_Surround', 'y', 57.5, 85.4, 57.5, 83.78);
  for (const side of ['Left', 'Right'])
    remap(body + 'Hinge_Cradle_' + side, 'y', 77.5, 86, 77.5, 84.18);
});

fitters.set("seqstudio.glb", ({ get, surface, remap }) => {
  const body = 'seqstudio__body', door = 'seqstudio__door';
  cutHingeRelief(get(body + 'Wraparound_upper_shell_1'));
  cutHingeRelief(get(body + 'Rolled_cobalt_surround'));
  for (const [base, arm, x] of [[9, 16, 17.1], [220, 208, 211.9]]) {
    remap(door + 'Hinge_arm_' + arm, 'x', arm - 4, arm + 4, x - 4, x + 4);
    // The arm ends on the sloping rear face of the door moulding.
    surface(door + 'Hinge_arm_' + arm, p => {
      p.z = 101 + (p.z - 96) / 28 * (252.25 - .55 * p.y);
    });
    remap(body + 'Upper_lid_hinge_' + base, 'y', 398, 420, 398, 432);
    remap(body + 'Upper_lid_hinge_' + base, 'z', 91, 115, 97, 110);
    if (base === 220)
      remap(body + 'Upper_lid_hinge_' + base, 'x', 216, 224, 216, 223);
  }
  surface(door + 'Moulded_door_return', p => {
    const back = 338 - .55 * p.y;
    p.z = back + 15.25 + (p.z - back) * 1.75 / 18;
  });
  // The graphite skin begins at y=90. Seat the two grip layers below it.
  surface(door + 'Recessed_grip_well', p => {
    const depth = p.z + .55 * p.y - 338;
    p.y = 75 + (p.y - 75) * 15 / 16;
    p.z = 338 - .55 * p.y + 17 + (depth - 13) * 1.2 / 6;
  });
  surface(door + 'Grip_insert', p => {
    const back = 338 - .55 * p.y;
    // Preserve the leading bevel, which sets the fully open height.
    if (p.z - back < 19.5)
      p.z = back + 18.21 + (p.z - back - 17) * 1.29 / 2.5;
  });
  // The 0.65 mm floor fillet projected into the plate skirt. Widen only
  // the inner contour and stop the outside flange at the septum rim.
  surface('seqstudio__plate_holderIndexed_plate_nest', p => {
    if (Math.abs(p.x - 103) < 66 && Math.abs(p.z - 192) < 45) {
      p.x = 103 + (p.x - 103) * 1.006;
      p.z = 192 + (p.z - 192) * 1.010;
    } else if (p.x > 168.5) {
      p.x = 168.5 + (p.x - 168.5) * 2.5 / 4.5;
    }
  });
  for (const hx of [26, 189]) {
    remap('seqstudio__sample_trayInner_lid_bearing_' + hx, 'y', 104, 121.5, 104, 118.95);
    remap('seqstudio__tray_lidInner_lid_hinge_leaf_' + hx, 'y', 118, 126, 119, 126);
    remap('seqstudio__tray_lidInner_lid_hinge_leaf_' + hx, 'z', 124, 136, 128.85, 136);
  }
});

fitters.set("bd_facsariaiii_plate_loader.glb", ({ get }) => {
  // 以 3 mm 铰筒半径对齐 405 mm 处腔壁，保留 0.25 mm 装配间隙。
  get("SampleInjectionShield").position.x -= .00125;
  // 废液罐连同盖和接头平移，保留清洗罐、鞘液罐两侧 2 / 3 mm 间隙。
  get("bd_facsariaiii__waste_tank").position.x += .072;
});

fitters.set("biotage_selekt.glb", ({ get }) => {
  // 托盘、拉手和样架仍沿原导轨中心线滑出。
  get("biotage_selekt__bay_side_posts").position.x -= .00075;
});

fitters.set("buchi_lyovapor_l250.glb", ({ get }) => {
  // 保留上缘下口高度 866 mm，顶面恰好承托 875 mm 高的盖底。
  const rim = get("accessory_top_rim");
  rim.position.z -= .0015;
  rim.scale.z *= 9 / 12;
});

fitters.set("protein_sec.glb", ({ get, localSurface, fit }) => {
  // 两个实心圆柱端面与瓶身贴合，保持瓶身、底座下沿及盖顶高度。
  fit("InputVialSocket", "y", null, 43);
  fit("InputVialCap", "y", 73, null);
  // 只扩大下门板内侧倒角，斜面距铰轴 5.85 / sqrt(2) mm，避开半径 4 mm 的铰筒。
  const lower = get("CollectorDoorLowerPanel");
  localSurface(lower, p => {
    if (p.y < -21.9 && p.z < 0)
      p.z += 3.92;
    else if (p.z < -4 && p.y < 0)
      p.y += 3.92;
  });
  lower.geometry.computeVertexNormals();
  // 六个相同的匣位，导轨落在扩宽的托座上，外沿不变。
  // 每侧为 128 mm 宽的可拆板匣留出 0.25 mm，不改变板匣和孔板。
  const numbered = (base, i) => get(i ? base + "_" + i : base);
  for (let slot = 0; slot < 6; slot++) {
    numbered("CassetteSocket", slot).scale.x *= 132 / 128;
    for (let side = 0; side < 2; side++) {
      const rail = numbered("CassetteGuide", 2 * slot + side);
      rail.scale.x *= 1.75 / 3;
      rail.position.x += side ? .000625 : -.000625;
      rail.scale.y *= 5.5 / 7;
      rail.position.y += .00075;
    }
  }
  // 右承轨止于机壁内侧，卡扣底面贴在托盘上，保留外露尺寸和承托范围。
  const support = get("CollectorRightTrayRail");
  support.scale.x *= 8.5 / 12;
  support.position.x -= .00175;
  const latch = get("CassetteCatch");
  latch.scale.y *= 6 / 8;
  latch.position.y += .001;
  // 板匣拉手与整托把手分别贴在各自的前端面，保持外侧抓取面不变。
  const pull = get("CassettePull");
  pull.scale.z *= 13 / 16;
  pull.position.z += .0015;
  const handle = get("CassetteTrayHandle");
  handle.scale.z *= 20 / 19;
  handle.position.z -= .0005;
});

fitters.set("surface_dvsresolution.glb", ({ get, localSurface, fit, surface }) => {
  // 两个腔口与外缘都落在密封圈下表面 634.5 mm，底座与把手不动。
  const part = name => get("surface_dvsresolution__" + name);
  // 两侧托板承托瓶底，支架退至瓶后。密封环落在瓶口并贴合瓶盖内壁。
  for (const stem of ["reservoir", "reservoir_b"]) {
    fit(part(stem + "_bracket").name, "y", 40.5);
    fit(part(stem + "_bracket").name, "z", null, 636);
    fit(part(stem + "_shelf").name, "y", null, 40.5);
    fit(part(stem + "_shelf").name, "z", null, 480);
    const seal = part(stem + "_seal").name;
    fit(seal, "z", 652);
    const x = stem === "reservoir" ? -176 : 176;
    surface(seal, p => {
      if (Math.hypot(p.x - x, p.y - 4) > 15) {
        p.x = x + (p.x - x) * 15.4 / 16;
        p.y = 4 + (p.y - 4) * 15.4 / 16;
      }
    });
  }

  // 同侧双管原来共用一个弯点。保留原管径、接口轴线和四圈网格，
  // 分开弯点，右侧绕过传感器及其支座，端面分别贴合浸管顶端和歧管。
  for (const [name, inlet, elbow, outlet] of [
    ["reservoir_route_0", -179, -120, -90],
    ["reservoir_route_1", -173, -108, -74],
    ["reservoir_b_route_0", 173, 198, 90],
    ["reservoir_b_route_1", 179, 212, 106],
  ]) {
    const tube = part(name);
    const centers = [
      [inlet, 4, 730], [inlet, 30, 786],
      [elbow, 128, 821], [outlet, 228, 720.5],
    ].map(xyz => new THREE.Vector3(...xyz));
    const frames = centers.map((center, i) => {
      const axis = i === 0 || i === 3 ? new THREE.Vector3(0, 0, i ? -1 : 1)
        : centers[i + 1].clone().sub(centers[i - 1]).normalize();
      const v = axis.clone().cross(new THREE.Vector3(-1, 0, 0)).normalize();
      return [v.clone().cross(axis), v];
    });
    if (tube.geometry.attributes.position.count !== 66) throw new Error("DVS 储液管网格已变更");
    localSurface(tube, (p, i) => {
      if (i >= 64) return p.copy(centers[i === 64 ? 0 : 3]);
      const ring = Math.floor(i / 16), theta = i * Math.PI / 8;
      const [u, v] = frames[ring];
      p.copy(centers[ring]).addScaledVector(u, 1.4 * Math.cos(theta)).addScaledVector(v, 1.4 * Math.sin(theta));
    });
    tube.geometry.computeVertexNormals();
  }

  for (const name of ["chamber", "reference_chamber"]) {
    localSurface(part(name), p => { if (p.z > 0)
      p.z -= .5; });
    localSurface(part(name + "_rim"), p => { if (p.z > 77)
      p.z -= .3; });
  }
  // 活门右边让出半径 8 mm 的端挡，合页端头仍搭接转套，距半径 4 mm 的固定销 0.5 mm。
  localSurface(part("door"), p => { if (p.x > -3)
    p.x -= 8.25; });
  for (const index of [0, 1]) {
    localSurface(part("door_hinge_leaf_" + index), p => { if (p.x > 0)
      p.x -= 7.5; });
  }
});

fitters.set("rigaku_miniflex600.glb", ({ get, localSurface }) => {
  // 测角仪同轴轴头止于样品架后端面，保留端面倒角和样品架位置。
  localSurface(get("Cylinder009_2"), p => { if (p.y < 0) p.y += 32; });
  // 机壳由九件独立倒角实体合并。核对右门柱的边界，避免误改相邻横梁。
  const frame = get("rigaku_miniflex600__housing").getObjectByName("Cube001");
  const { index, attributes } = frame.geometry;
  const jamb = new Set(index.array.subarray(-188 * 3));
  const bounds = new THREE.Box3();
  const vertex = new THREE.Vector3();
  for (const i of jamb)
    bounds.expandByPoint(vertex.fromBufferAttribute(attributes.position, i));
  const expected = [274, -190, 190, 288, -158, 640];
  if ([...bounds.min, ...bounds.max].some((value, i) => Math.abs(value * 1000 - expected[i]) > .01)) {
    throw new Error("Rigaku MiniFlex600 右门柱网格与预期不符");
  }
  // 原前沿 190 mm，铰筒轴深度 177 mm、半径 11 mm，后退至 165.75 mm。
  localSurface(frame, (p, i) => { if (jamb.has(i))
    p.y += 24.25; });
});
