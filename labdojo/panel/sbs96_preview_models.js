import { withModelClearances } from "./model_clearances.js";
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
  "chemlab-assets/bmg_clariostarplus.glb": reader,
  "absorbance_reader.glb": [{ anchor: "SamplePlate", body: "PlateFrame", reversedRows: true }],
  "chemlab-derived/biotage_extrahera_classic_roof.glb": extrahera,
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

// Archived URLs use the same anchor bindings as the current assets.
models.set("chemlab-assets/azenta_a4s.glb", models.get("azenta_a4s.glb"));
models.set("chemlab-assets/biotage_extrahera.glb", models.get("biotage_extrahera.glb"));
models.set("chemlab-assets/genevac_mivac2.glb", models.get("genevac_mivac2.glb"));
models.set("chemlab-derived/biotage_extrahera_classic_carousel.glb", models.get("biotage_extrahera_classic_carousel.glb"));
models.set("transport/planar_mover_c.glb", models.get("workcells/planar_motor_platform/planar_mover_c.glb"));
models.set("transport/planar_mover_d.glb", models.get("workcells/planar_motor_platform/planar_mover_d.glb"));
models.set("transport/planar_plate_a.glb", models.get("workcells/planar_motor_platform/planar_plate_a.glb"));
models.set("transport/planar_plate_b.glb", models.get("workcells/planar_motor_platform/planar_plate_b.glb"));
models.set("transport/rail_plate.glb", models.get("workcells/shared/rail_plate.glb"));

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
  // The miVac baskets have a 145.5 mm floor, 14.35 mm plates and 3.5 mm
  // stacking frames. Seat each layer without scaling the plate or its wells.
  if (previews[0]?.anchor === "genevac_mivac2__plate_0") {
    for (let i = 0; i < 6; i++) {
      const plate = gltf.scene.getObjectByName(`genevac_mivac2__plate_${i}`);
      if (plate) plate.position.z += [-.000325, .000525, .001375][i % 3];
    }
    for (const side of ["left", "right"]) {
      for (let i = 0; i < 2; i++) {
        const frame = gltf.scene.getObjectByName(`genevac_mivac2__stacker_${side}_${i}`);
        if (frame) frame.position.z += [.00135, .0022][i];
      }
    }
  }
  if (previews === reader) {
    const label = gltf.scene.getObjectByName("bmg_clariostarplus__carrier_label");
    if (label) {
      label.position.x += .003;
      label.position.y += .001;
    }
  }
  return gltf;
}

// These GLBs export loose plates in world coordinates. Keep the authored pose
// while making each plate follow the seat through every inspection frame.
const plateSeats = new Map([
  ["hamilton_microlab_star.glb", [["active_plate_carrier", "microplate_assay_96well"]]],
  ["spt_labtech_dragonfly_discovery.glb", [["stage_y", "microplate_384"]]],
  ["spt_labtech_mosquito_hv.glb", [["deck_y_stage", "microplate_384"]]],
  ["carterra_lsa_lsaxt.glb", [["deck_stage_y", "sample_microplate_384"]]],
  ["revvity_labchip_gxii_touch.glb", [["plate_stage_y", "microplate_96well"]]],
  ["inheco_scila_odtc_thermoshake.glb", [["Link_scila_drawer_1", "Link_scila_plate_96"]]],
]);

function seatPreviewPlates(gltf, seats) {
  for (const [seatName, plateName] of seats) {
    const seat = gltf.scene.getObjectByName(seatName);
    const plate = gltf.scene.getObjectByName(plateName);
    if (seat && plate && plate.parent !== seat) seat.attach(plate);
  }
  return gltf;
}

export function loadPanelModel(loader, url) {
  const key = new URL(url, globalThis.location?.href ?? "http://localhost/").pathname.split("/models/")[1];
  const pf400 = pf400VariantForKey(key);
  if (pf400) return assemblePf400Variant(loader, url, pf400, loadGlb);
  const seats = plateSeats.get(key);
  const previews = models.get(key);
  const loading = previews && !seats ? loadModelWithPreviews(loader, url, previews) : loadGlb(loader, url);
  return withModelClearances(key, seats ? loading.then(gltf => seatPreviewPlates(gltf, seats)) : loading);
}
