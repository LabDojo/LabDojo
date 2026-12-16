export const assemblyView = {
  plate_analysis_cell: {
    name: 'workcell_analysis', kind: 'stages', caption: 'analysis_caption',
    direction: [0, 1.15, 1], fitMargin: .985, pan: [0, -.06], distanceScale: 1,
  },
  screening_cell: {
    name: 'workcell_screening', kind: 'stages', caption: 'screening_note', arm: true,
    direction: [.423, .554, .906], fitMargin: 1.035, pan: [0, -.125], distanceScale: 1,
  },
};

export function frameWorkcell(scene, view) {
  scene.resetView();
  const { camera, controls } = scene;
  const offset = camera.position.clone().sub(controls.target);
  const halfHeight = Math.tan(camera.fov * Math.PI / 360) * offset.length();
  camera.updateMatrixWorld();
  const shift = offset.clone().setFromMatrixColumn(camera.matrixWorld, 0)
    .multiplyScalar(view.pan[0] * halfHeight * camera.aspect);
  const up = offset.clone().setFromMatrixColumn(camera.matrixWorld, 1);
  controls.target.add(shift).addScaledVector(up, view.pan[1] * halfHeight);
  camera.position.copy(controls.target).addScaledVector(offset, view.distanceScale);
  scene.finishDefaultView();
}

function cameraAdjustment(scene) {
  if (scene.isDefaultView()) return null;
  const { position, target, zoom } = scene.defaultFrame;
  const distance = position.distanceTo(target);
  return {
    target: scene.controls.target.clone().sub(target).divideScalar(scene.size),
    offset: scene.camera.position.clone().sub(scene.controls.target).divideScalar(distance),
    zoomRatio: scene.camera.zoom / zoom,
  };
}

function restoreCamera(scene, adjustment) {
  if (!adjustment) return;
  const { position, target, zoom } = scene.defaultFrame;
  const distance = position.distanceTo(target);
  scene.controls.target.copy(target).addScaledVector(adjustment.target, scene.size);
  scene.camera.position.copy(scene.controls.target).addScaledVector(adjustment.offset, distance);
  scene.camera.zoom = zoom * adjustment.zoomRatio;
  scene.camera.updateProjectionMatrix();
  scene.controls.update();
  scene.drawSoon();
}

function addDeviceContacts(groups, surfaces, contacts, resources, shadows) {
  for (const group of groups) {
    const boxes = shadows.meshBoxes(group);
    const bottom = Math.min(...boxes.map(box => box.min.y));
    for (const surface of surfaces) {
      if (Math.abs(bottom - surface.max.y) > .004) continue;
      const base = shadows.shadowOnSupport(boxes, surface);
      if (!base) continue;
      const patch = shadows.contactShadowMesh(resources);
      patch.scale.set(base.width, base.depth, 1);
      patch.position.set(base.x, base.y, base.z);
      contacts.add(patch);
      break;
    }
  }
}

function addMapContacts(stage, contacts, resources, shadows, floor) {
  const { instances, manifest } = stage.assembly;
  const benches = manifest.instances.filter(i => i.name.endsWith('_worktop'))
    .map(i => stage.bounds.clone().setFromObject(instances.get(i.name).group));
  const devices = manifest.instances
    .filter(i => manifest.parts[i.part].type === 'model' && !i.parent &&
      (i.name === i.part || i.name.startsWith('arm_m')))
    .map(i => instances.get(i.name).group);
  addDeviceContacts(devices, benches, contacts, resources, shadows);

  // Both raised benches on the screening station cast their own floor footprint.
  const surfaces = [...benches];
  const rail = stage.bounds.clone().makeEmpty();
  for (const { name, part } of manifest.instances) {
    if (part === 'rail' || part === 'stator') rail.expandByObject(instances.get(name).group);
  }
  if (!rail.isEmpty()) surfaces.push(rail);
  floor.opacity = .21;
  for (const box of surfaces) {
    const center = box.getCenter(stage.center.clone());
    const foot = shadows.contactShadowMesh(resources);
    foot.material = floor;
    foot.scale.set((box.max.x - box.min.x) * 1.29, (box.max.z - box.min.z) * 1.48, 1);
    foot.position.set(center.x, stage.bounds.min.y - .001, center.z);
    contacts.add(foot);
  }
}

// The recorded rail layouts have raised worktops above the full-width base.
function addRecordedContacts(stage, contacts, resources, shadows) {
  const tops = stage.model.getObjectByName('rail_side_benches')?.children || [];
  const supports = tops.filter(m => m.name.endsWith('_top'));
  // Keep the white instrument shells distinct from the two support heights.
  for (const top of supports) top.material.color.setHex(0xd3dce1);
  const bench = stage.model.getObjectByName('bench');
  if (bench) {
    bench.material.color.setHex(0xc1cbd5);
    supports.push(bench);
  }
  const surfaces = supports.filter(Boolean).map(mesh => stage.bounds.clone().setFromObject(mesh));
  const devices = new Map(stage.workcellModels);
  if (stage.railWorkcell) {
    devices.delete(stage.railWorkcell.armId);
    devices.set('rail_track', stage.railWorkcell.railModel);
  }
  addDeviceContacts(devices.values(), surfaces, contacts, resources, shadows);
  if (stage.lighting.floor) {
    stage.lighting.floor.material.color.setHex(0x172738);
    stage.lighting.floor.material.opacity = .22;
    stage.lighting.floor.scale.multiplyScalar(1.25);
    stage.lighting.floor.visible = true;
  }
}

// Shared studio settings, scoped to the mounted map or recorded workcell.
export async function lightWorkcell(stage) {
  const { model, scene, renderer, lighting, assembly } = stage;
  if (!model || !(assembly || stage.workcellModels)) return;
  const [{ NeutralToneMapping, Group, DirectionalLight, PCFShadowMap }, shadows] = await Promise.all([
    import('three'), import('./contact_shadows.js'),
  ]);
  if (stage.model !== model) return;
  const hemi = lighting.group.children.find(light => light.isHemisphereLight);
  const { toneMapping, toneMappingExposure } = renderer;
  const { environmentIntensity } = scene;
  // A centered lens keeps the shared transfer edge parallel to the track.
  const fov = stage.camera.fov;
  if (assembly) {
    stage.camera.fov = 24;
    stage.camera.updateProjectionMatrix();
  }
  const ambient = hemi.intensity;
  const shadow = lighting.key.shadow;
  const oldSize = shadow.mapSize.x;
  const oldStrength = shadow.intensity;
  const keyIntensity = lighting.key.intensity;
  const shadowType = renderer.shadowMap.type;
  const radius = shadow.radius;
  const rim = new DirectionalLight(0xe7f5ff, .88);
  rim.position.set(-1.75, 2.15, -4);
  const front = new DirectionalLight(0xf8fbff, .46);
  front.position.set(1.1, 1, 6);
  scene.add(rim, front);
  lighting.key.intensity = 1.28;
  renderer.shadowMap.type = PCFShadowMap;
  shadow.radius = 7;
  shadow.intensity = .32;
  const resizeShadow = size => {
    if (shadow.mapSize.x === size) return;
    shadow.map?.dispose();
    shadow.map = null;
    shadow.mapSize.setScalar(size);
  };
  renderer.toneMapping = NeutralToneMapping;
  renderer.toneMappingExposure = 1.01;
  hemi.intensity = .54;
  scene.environmentIntensity = .97;
  if (lighting.receiver) lighting.receiver.material.opacity = .055;
  const profile = lighting.profile;
  if (renderer.capabilities.maxTextureSize >= 2048) {
    // Keep the desktop map crisp after a narrow viewport switches back.
    if (profile.framing === 'tight') {
      lighting.profile = { ...profile, shadowSize: 2048, texelTarget: .001 };
    }
    if (!lighting.narrow) resizeShadow(2048);
  }
  const contacts = new Group();
  const resources = shadows.contactShadowResources();
  resources.material.color.setHex(0x172738);
  resources.material.opacity = .56;
  const floor = resources.material.clone();
  if (assembly) addMapContacts(stage, contacts, resources, shadows, floor);
  else addRecordedContacts(stage, contacts, resources, shadows);
  scene.add(contacts);
  lighting.invalidate();
  function release() {
    model.removeEventListener('removed', release);
    scene.remove(contacts);
    resources.geometry.dispose();
    resources.material.map.dispose();
    resources.material.dispose();
    floor.dispose();
    if (assembly) {
      stage.camera.fov = fov;
      stage.camera.updateProjectionMatrix();
    }
    scene.remove(rim, front);
    lighting.key.intensity = keyIntensity;
    renderer.shadowMap.type = shadowType;
    shadow.radius = radius;
    hemi.intensity = ambient;
    scene.environmentIntensity = environmentIntensity;
    Object.assign(renderer, { toneMapping, toneMappingExposure });
    shadow.intensity = oldStrength;
    lighting.profile = profile;
    resizeShadow(oldSize);
  }
  model.addEventListener('removed', release);
}

export async function loadWorkcellAssembly(Assembly, loader, id, signal) {
  const { kind } = assemblyView[id];
  const source = new URL(`/api/assembly/${encodeURIComponent(id)}`, location.href);
  const response = await fetch(source, { signal });
  if (!response.ok) throw new Error('Assembly manifest unavailable');
  const manifest = await response.json();
  if (signal?.aborted) throw new DOMException('Assembly request superseded', 'AbortError');
  if (manifest.id !== id || manifest.kind !== kind) throw new Error('Unexpected assembly manifest');
  if (kind === 'stages' && [manifest.stages, manifest.tracks, manifest.holds].some(list => list.length)) {
    throw new Error('Unexpected motion in a static preview');
  }
  return Assembly.build(manifest, loader);
}
