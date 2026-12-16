import { Box3, BufferGeometry, Float32BufferAttribute, Matrix4, Vector3 } from "three";
import { loadSbs96Plate, makeSbs96Plate } from "./sbs96_plate.js";
import {
  fetchDecodedGlbBuffer,
  isReleaseBundle,
  loadDecodedGlb,
  resolvePanelModelUrl,
} from "./release_models.js";
import { assemblePf400Variant, pf400VariantForKey } from "./pf400_parts.js";

// Do not replace every node named "plate". These are measured SBS display
// placeholders. Device-specific conical, square-deep and column plates retain
// their own models. Preserve the original anchor even when it was itself a mesh.
const reader = [{ anchor: "bmg_clariostarplus__microplate", zUp: true }];
const extrahera = [
  { anchor: "extrahera__plate_96", body: "extrahera__plate_96__444", zUp: true, reversedRows: true, stretchGrid: true },
  { anchor: "extrahera__collection_plate", body: "extrahera__collection_plate__866", zUp: true, reversedRows: true, stretchGrid: true },
];
const standard = anchor => ({ anchor, reversedRows: true });
const inventory = Object.entries({
  StackerLeft: [3, 6, 9, 11, 15, 19],
  StackerRight: [1, 4, 8, 12, 16, 20],
}).flatMap(([name, levels]) => levels.map(level => ({
  anchor: `${name}Plate${level}`, yaw: Math.PI / 2, reversedRows: true,
})));
const models = new Map(Object.entries({
  "bmg_clariostarplus_robot_tray.glb": reader,
  "azenta_a4s.glb": [{
    anchor: "ahs__external_plate__00", zUp: true, yaw: Math.PI / 2,
    siblings: /^ahs__external_plate__(?!00$)\d{2}$/,
  }],
  "genevac_mivac2.glb": Array.from({ length: 6 }, (_, index) => ({
    anchor: `genevac_mivac2__plate_${index}`, zUp: true,
  })),
  "biotage_extrahera.glb": extrahera,
  "biotage_extrahera_classic_carousel.glb": extrahera,
  "plate_hotel.glb": [...inventory, standard("SamplePlate")],
  "workcells/shared/rail_plate.glb": [standard("SamplePlate")],
  "workcells/planar_motor_platform/planar_plate_a.glb": [standard("PlateA")],
  "workcells/planar_motor_platform/planar_plate_b.glb": [standard("PlateB")],
  "workcells/planar_motor_platform/planar_mover_c.glb": [standard("PlateC")],
  "workcells/planar_motor_platform/planar_mover_d.glb": [standard("PlateD")],
  "plate_shaker.glb": [standard("InspectionPlate")],
  "rgb_imager.glb": [standard("InspectionPlate")],
  "cell_imager.glb": [standard("InspectionPlate")],
  "plate_peeler.glb": [standard("InspectionPlate")],
  "reagent_dispenser.glb": [standard("CarrierPlate")],
  "nephelostar_plus.glb": [standard("SamplePlate")],
  "bd_facsariaiii_plate_loader.glb": [standard("LoaderPlate")],
  "protein_bli.glb": [standard("SampleMicroplate")],
}));

function boundsInFrame(node, frame) {
  const box = new Box3();
  const transform = new Matrix4();
  const point = new Vector3();
  const include = mesh => {
    const points = mesh.geometry?.getAttribute("position");
    if (!points) return;
    transform.multiplyMatrices(frame, mesh.matrixWorld);
    for (let i = 0; i < points.count; i++) {
      box.expandByPoint(point.fromBufferAttribute(points, i).applyMatrix4(transform));
    }
  };
  if (node.isMesh) include(node);
  else node.traverse(include);
  return box;
}

function replacePreview(model, template, spec) {
  const anchor = model.getObjectByName(spec.anchor);
  if (!anchor) return;
  const body = spec.body ? model.getObjectByName(spec.body) : anchor;
  if (!body) return;
  const canonicalToRaw = new Matrix4().extractRotation(anchor.matrixWorld);
  if (spec.zUp) canonicalToRaw.multiply(new Matrix4().makeRotationX(Math.PI / 2));
  if (spec.yaw) canonicalToRaw.multiply(new Matrix4().makeRotationY(spec.yaw));
  if (spec.reversedRows) canonicalToRaw.multiply(new Matrix4().makeScale(1, 1, -1));
  const rawToCanonical = canonicalToRaw.clone().invert();
  const dimensions = boundsInFrame(body, rawToCanonical);
  if (dimensions.isEmpty()) return;
  const center = dimensions.getCenter(new Vector3());
  center.y = dimensions.min.y;
  canonicalToRaw.setPosition(center.applyMatrix4(canonicalToRaw));
  const firstUnnamedChildMesh = body.children?.find((child) => child.isMesh && !child.name);
  const shade = (body.isMesh ? body : anchor.getObjectByName(`${spec.anchor}Body`) || firstUnnamedChildMesh)?.material;
  const light = shade?.color ? shade : undefined;
  const plate = makeSbs96Plate(template, {
    size: dimensions.getSize(new Vector3()).toArray(),
    surface: light,
    bottomColor: light?.color.clone().multiplyScalar(.56),
    stretchGrid: spec.stretchGrid,
  });
  plate.name = "SBS96WellGeometry";
  // A glTF mesh node can also be a tray/hold anchor. Discard its rendered
  // mesh alone so selectors, attachment matrices and visibility still work.
  if (anchor.isMesh) {
    anchor.geometry = new BufferGeometry().setAttribute("position", new Float32BufferAttribute([], 3));
  }
  for (const original of anchor.children) original.visible = false;
  if (spec.siblings) {
    for (const original of anchor.parent.children) {
      if (spec.siblings.test(original.name)) original.visible = false;
    }
  }
  plate.matrixAutoUpdate = false;
  plate.matrix.copy(anchor.matrixWorld).invert().multiply(canonicalToRaw);
  anchor.add(plate);
}

export function fetchGlbBuffer(url) {
  return fetchDecodedGlbBuffer(url);
}

function loadResolvedGlb(loader, effectiveUrl) {
  return loadDecodedGlb(loader, effectiveUrl);
}

function loadGlb(loader, url) {
  if (!isReleaseBundle()) {
    return loadResolvedGlb(loader, url);
  }
  return resolvePanelModelUrl(url).then((effectiveUrl) => loadResolvedGlb(loader, effectiveUrl));
}

async function loadModelWithPreviews(loader, url, previews) {
  const [gltf, template] = await Promise.all([loadGlb(loader, url), loadSbs96Plate(loader)]);
  if (!template) return gltf;
  gltf.scene.updateWorldMatrix(true, true);
  for (const preview of previews) replacePreview(gltf.scene, template, preview);
  return gltf;
}

export function loadPanelModel(loader, url) {
  const key = new URL(url, globalThis.location?.href ?? "http://localhost/").pathname.split("/models/")[1];
  const pf400 = pf400VariantForKey(key);
  if (pf400) return assemblePf400Variant(loader, url, pf400, loadGlb);
  const previews = models.get(key);
  // Return the loader promise directly so the overview can draw as soon as the model resolves.
  if (!previews) return loadGlb(loader, url);
  return loadModelWithPreviews(loader, url, previews);
}
