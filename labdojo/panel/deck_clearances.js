// Moving decks, carriers and their enclosures. Values passed to the
// fitting helpers are rest-frame millimetres. Per-node travel uses metres.
import * as THREE from "three";
import { rebuildHinges } from "./hinge_geometry.js";

export const deckClearances = new Map();

deckClearances.set("inheco_scila_odtc_thermoshake.glb", ({ get, move, fit }) => {
  // Relocate both front copper pillars outboard of the sliding pan.
  move("SCILA_CuPillar_-0127_-0089", 12);
  move("SCILA_CuPillar_-0243_-0089", -12);
  fit("SCILA_Plinth_Face", "x", -264.5, -107.5);
  fit("ODTC_Wall_Rear", "z", null, -102.5);
  // Align support faces with the underside of each unchanged plate.
  const seat = (name) => new THREE.Box3().setFromObject(get(name), true).min.y * 1000;
  const underside = seat("ODTC_PCRPlate_Skirt");
  fit("ODTC_Block_Body", "y", null, underside - .35);
  fit("ODTC_96Wells", "y", null, underside);
  fit("TShake_Peltier_Deck", "y", null, seat("TShake_Plate_Base"));
});

deckClearances.set("liconic_stx44_dc2sa.glb", ({ key, move, fit }) => {
  const prefix = key.slice(0, -4) + "__";
  const body = prefix + "body";
  move(prefix + "service_door", 0, 0, 11);
  for (let a of [463, 1170])
    move(body + "door_hinge_pin_" + a, 0, 0, 11);
  fit(prefix + "service_doorformed_outer_skin", "y", null, 1229.5);
  for (let sign of [-1, 1])
    move(body + "gate_guide_" + sign, 1.4 * sign);
  fit(body + "front_inner_seal", "z", null, 210.65);
  fit(body + "front_inner_seal", "x", null, 197.25);
  fit(prefix + "glass_dooranodized_frame", "x", null, 198.0);
  fit(body + "door_hinge_pin_463", "y", 475.2, null);
  fit(body + "door_hinge_pin_1170", "y", 1182.2, null);
  fit(body + "glass_hinge_pin_463", "y", 482.2, null);
  fit(body + "glass_hinge_pin_1170", "y", 1190.2, null);
});

deckClearances.set("liconic_stx44_dfsa.glb", deckClearances.get("liconic_stx44_dc2sa.glb"));

deckClearances.set("thermo_cytomat_incubator.glb", ({ move, fit }) => {
  // Rear hatch, support rails and carriage.
  fit("Gate_UpperHood", "z", null, -269);
  move("TransferGate_SealingLip", 0, 0, -1.6);
  move("Rear_HexScrew_-008_026", -7);
  for (let sign of [-1, 1]) {
    move("TransferStation_CornerPin_" + sign + "_-1", 0, 0, -19);
    fit("TransferStation_SupportRail_" + sign, "z", null, -270);
  }
  fit("TransferStation_SubPlate", "z", null, -269);
  fit("Shovel_RearSpine", "y", 253.5, 257.5);
  fit("ZElev_CrossBridge", "y", null, 252.8);
  // Front service doors.
  move("outer_service_door", 0, 0, 12);
  for (const side of ["T", "B", "L", "R"])
    fit("Door_Gasket_" + side, "z", side === "R" ? 217 : 214.5, null);
  // At 0.67 rad the elbows sweep closest to the fixed jamb. A 222 mm
  // outer edge leaves 0.59 mm, including the arc between sampled poses.
  for (const name of ["Door_ConduitElbowBot", "Door_ConduitElbowTop", "Door_FlexConduit"]) {
    move(name, -13, -65);
    if (name !== "Door_FlexConduit")
      fit(name, "x", 203.85, 222);
  }
  fit("Door_FlexConduit", "y", 602.8, 779.2);
  fit("Chassis_BaseFrontLip", "y", null, 22.5);
  fit("Door_MainPanel", "y", 26.5, null);
  fit("InnerGlass_Pane", "x", null, 182.4);
});

deckClearances.set("agilent_vspin_centrifuge.glb", ({ get, move, fit }) => {
  // Fit door to the slot behind the jamb, retaining the full 72 mm rise.
  for (const side of ["L", "R"]) {
    fit("bowl_aperture_bridge_" + side, "z", null, 189.9);
    fit("aperture_liner_" + side, "z", 219.6, null);
    fit("loader_fork_tine_" + side, "z", 220, null);
    fit("loader_fork_pad_" + side, "z", 220, null);
  }
  fit("aperture_liner_bot", "y", null, 59.8);
  fit("aperture_liner_bot", "z", 219.6, null);
  fit("aperture_liner_top", "z", 219.6, null);
  fit("aperture_liner_top", "y", 120, null);
  fit("front_door_panel", "y", 59.5, 118);
  move("front_door_top_bar", 0, -13);
  for (const [name, a, b] of [["front_door_clevis_L", -96.5, -89], ["front_door_guide_R", 89, 101]]) {
    fit(name, "x", a, b);
    fit(name, "z", 190.4, 211);
    fit(name, "y", 110, 118);
  }
  // The bolt retracts left from the top edge of the door before lifting.
  get("door_lock_pin_pivot").userData.panelTravel = [-.014, 0, 0];
  move("door_lock_pin_pivot", 0, 37, -11);
  move("door_lock_solenoid_body", -10, 37, -4);
  move("door_lock_bracket", -10, 37, -4);
  move("door_guide_rod_R", -3.6, 0, 1.2);
  move("pneumatic_door_cylinder", 5.5, 0, .2);
  fit("door_lock_bolt", "x", -99, -88.5);
  fit("door_lock_spring_collar", "x", -99, -95);
  fit("door_lock_spring_collar", "z", 199.6, 210.4);
  fit("door_lock_spring_collar", "y", 119.6, 130.4);
  fit("loader_carriage_block", "z", null, 364.5);
  fit("loader_carriage_block", "y", 42.5, null);
  fit("loader_t_bridge_top", "y", 100.5, null);
  fit("loader_t_bridge_column", "y", null, 102);
  // The bearing must fit between the inboard bucket lips at z=7 and 33 mm.
  fit("bldc_stator_housing", "y", null, 87.55);
  fit("bldc_bearing_collar", "y", 87.55, null);
  fit("bldc_bearing_collar", "x", -12.5, 12.5);
  fit("bldc_bearing_collar", "z", 7.5, 32.5);
  fit("rotor_spindle_shaft", "x", -10, 10);
  fit("rotor_spindle_shaft", "z", 10, 30);
  fit("rotor_spindle_shaft", "y", 105.01, 121.0078);
  fit("bucket1_floor", "y", null, 93.1139);
  fit("bucket2_floor", "y", null, 93.1139);
  // Keep the jamb inserts inside the guide spacing and retain the rod seats.
  fit("bowl_aperture_bridge_L", "x", -90.1, null);
  fit("bowl_aperture_bridge_R", "x", null, 95);
  fit("pneumatic_door_cylinder", "y", 58.003, null);
  fit("door_guide_rod_R", "y", 56.999, null);
  fit("door_lock_solenoid_body", "x", -121, -97);
  fit("door_lock_bracket", "x", -120, -111);
  fit("door_lock_solenoid_body", "z", 190.8, 199.58);
  fit("door_lock_bracket", "z", null, 191);
});

deckClearances.set("bionex_hig_centrifuge.glb", ({ get, editableGeometry, move, fit }) => {
  // Mesh batches in this asset combine disconnected parts by finish.
  // Operate in rest-frame mm and retain the imported UVs, groups and hierarchy.
  const reshape = (name, fn) => {
    get(name).traverse(n => {
      if (!n.isMesh) return;
      const geometry = n.geometry = editableGeometry(n.geometry);
      const attr = geometry.attributes.position;
      const inverse = n.matrixWorld.clone().invert(), p = new THREE.Vector3();
      for (let i = 0; i < attr.count; i++) {
        p.fromBufferAttribute(attr, i).applyMatrix4(n.matrixWorld).multiplyScalar(1000);
        if (!fn(p)) continue;
        p.multiplyScalar(.001).applyMatrix4(inverse);
        attr.setXYZ(i, p.x, p.y, p.z);
      }
      attr.needsUpdate = true;
      geometry.computeBoundingBox();
      geometry.computeBoundingSphere();
    });
  };
  // Axial running clearance and hinge alignment above the swing buckets.
  move("Link_access_clamshell_door", 0, 26);
  move("access_clamshell_door__clamshell_matte_black", 0, -20);
  move("access_clamshell_door__elastomer_black", 0, -20);
  reshape("chassis_base__billet_aluminum", p => {
    if (p.y > 205 && p.z > 30 && p.z < 75)
      p.y = 238 + (p.y - 206) * .74;
    else if (p.y > 115 && p.z > 50 && Math.abs(p.x) < 25)
      p.y = 118 + (p.y - 118) * .94;
    else
      return false;
    return true;
  });
  reshape("chassis_base__brass_hardware", p => {
    if (p.y > 200 && p.z > 10 && p.z < 80)
      p.y = 254 + (p.y - 228) * .78;
    else if (p.z > 200) {
      // Sliding pin runs on the tangent of the guide, including at full retraction.
      p.x = -138.3 + (p.x + 108) * 3.2;
      p.z -= 48;
      p.y += 23.59;
    } else
      return false;
    return true;
  });
  reshape("chassis_base__clamshell_matte_black", p => {
    if (p.z > 60 && p.x > 40 && p.x < 80) {
      p.y -= 13;
      p.x -= 24;
    } else if (p.x > 117 && p.z > 0)
      p.y += 20;
    else if (p.z > 190 && p.x < 0) {
      p.x -= 32;
      p.z -= 48;
      p.y += 38;
    } else
      return false;
    return true;
  });
  reshape("access_clamshell_door__polished_chrome_steel", p => {
    if (p.z > 70) {
      p.y -= 20;
      return true;
    }
    p.x *= .954;
    return true;
  });
  // The hinge cheeks meet the side wall of the narrower cover.
  reshape("access_clamshell_door__billet_aluminum", p => {
    p.x = Math.sign(p.x) * (89 - (89 - Math.abs(p.x)) * 1.24);
    return true;
  });
  fit("access_clamshell_door__elastomer_black", "x", -79.5, 79.5);
  fit("access_clamshell_door__clamshell_matte_black", "x", -80.6, 80.6);
  reshape("access_clamshell_door__clamshell_matte_black", p => {
    if (p.z > 55) return false;
    p.z = 55 + (p.z - 55) * .745;
    return true;
  });
  reshape("rotor_spindle__polished_chrome_steel", p => {
    if (Math.abs(p.x) > 15.1 || p.y > 163) return false;
    if (p.y < 129)
      p.y = 159.55;
    return true;
  });
  move("Link_door_lock_pin", 2.8, 38, -48);
  get("Link_door_lock_pin").userData.panelTravel = [-.014, 0, 0];
});

deckClearances.set("spt_labtech_mosquito_hv.glb", ({ fit }) => {
  fit("SpoolStub_L", "x", -34, -21.8);
  fit("SpoolStub_R", "x", 21.8, 34);
});

// The original Hamilton reagent carrier is solid, with only two triangles
// across its top. Keep the bevels, cut a pocket for each tube and trough,
// and close each pocket against its own measured bottom.
function recessCarrier(body, holders, editableGeometry) {
  const mesh = body.getObjectByProperty("isMesh", true);
  const geometry = editableGeometry(mesh.geometry);
  geometry.computeBoundingBox();
  const top = geometry.boundingBox.max.y;
  const { position, normal } = geometry.attributes;
  // Use the Z,X plane so triangulation bridges across the troughs.
  // The other direction merges four collinear rim edges into one.
  const outer = [], positions = [], normals = [];
  const p = new THREE.Vector3(), n = new THREE.Vector3();
  for (let i = 0; i < position.count; i++) {
    if (position.getY(i) === top) outer.push(new THREE.Vector2(position.getZ(i), position.getX(i)));
  }
  if (outer.length !== 4) throw new Error("Unexpected Hamilton carrier top");
  const center = new THREE.Box2().setFromPoints(outer).getCenter(new THREE.Vector2());
  const angle = v => Math.atan2(v.y - center.y, v.x - center.x);
  outer.sort((a, b) => angle(a) - angle(b));
  for (let i = 0; i < geometry.index.count; i += 3) {
    const indices = [0, 1, 2].map(j => geometry.index.getX(i + j));
    if (indices.every(k => position.getY(k) === top)) continue;
    for (const k of indices) {
      positions.push(...p.fromBufferAttribute(position, k));
      normals.push(...n.fromBufferAttribute(normal, k));
    }
  }

  const inverse = mesh.matrixWorld.clone().invert();
  const centerPoint = new THREE.Vector3();
  const holes = [];
  function triangle(a, b, c) {
    positions.push(...a, ...b, ...c);
    THREE.Triangle.getNormal(a, b, c, n);
    normals.push(...n, ...n, ...n);
  }
  function cap(outline, holes, y) {
    const verts = outline.concat(...holes).map(v => new THREE.Vector3(v.y, y, v.x));
    for (const [a, b, c] of THREE.ShapeUtils.triangulateShape(outline, holes)) {
      triangle(verts[a], verts[b], verts[c]);
    }
  }
  for (const holder of holders) {
    const box = new THREE.Box3().setFromObject(holder, true);
    const { x, z } = box.getCenter(centerPoint);
    const radius = .00735;
    const rim = holder.name.startsWith("DNATube")
      ? Array.from({ length: 24 }, (_, i) => {
          const angle = i * Math.PI / 12;
          return [x + radius * Math.cos(angle), z + radius * Math.sin(angle)];
        })
      : [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([a, b]) =>
          [x + a * .0098, z + b * .0704]);
    const floor = rim.map(([x, z]) => new THREE.Vector3(x, box.min.y - .000001, z).applyMatrix4(inverse));
    const lip = floor.map(v => v.clone().setY(top));
    const hole = floor.map(v => new THREE.Vector2(v.z, v.x));
    holes.push(hole);
    cap(hole, [], floor[0].y);
    for (let i = 0; i < rim.length; i++) {
      const j = (i + 1) % rim.length;
      triangle(lip[i], floor[i], lip[j]);
      triangle(lip[j], floor[i], floor[j]);
    }
  }
  cap(outer, holes, top);
  mesh.geometry = new THREE.BufferGeometry();
  mesh.geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  mesh.geometry.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
  mesh.geometry.computeBoundingBox();
  mesh.geometry.computeBoundingSphere();
}

deckClearances.set("hamilton_microlab_star.glb", ({ get, move, fit, editableGeometry }) => {
  const bottom = new THREE.Box3().setFromObject(get("SourcePlate_-004"), true).min.y;
  fit("PlateCar1_Body", "y", null, bottom * 1000 - .001);
  fit("RgtCar_Body", "y", 205.03, null);
  const tubes = Array.from({ length: 12 }, (_, i) => get("DNATube_" + Math.floor(i / 2) + "_" + i % 2));
  const troughs = Array.from({ length: 4 }, (_, i) => get("ReagentTrough_" + i));
  recessCarrier(get("RgtCar_Body"), [...tubes, ...troughs], editableGeometry);
  fit("ActivePlateCar_MainBlock", "y", 205.2, null);
  fit("Gantry_XSaddle", "z", -208.8, null);
  fit("Cover_MidHingeBar", "x", -773.5, 773.5);
  fit("Cover_InterlockStriker", "z", 383, 387.51);
  // 用顶梁中线作轴，同时补偿子节点，闭合姿态不变。
  const cover = get("front_cover");
  for (const child of cover.children) {
    child.position.y += .005;
    child.position.z -= .002;
  }
  move("front_cover", 0, -5, 2);
  fit("Cover_TopHingeBar", "y", 761.5, 772.5);
  fit("Cover_TopHingeBar", "z", 386.5, 396.5);
});

deckClearances.set("beckman_biomek_i5_i7.glb", ({ get, editableGeometry, move, fit }) => {
  // 前门位于竖直边轨之间，关门下沿高于底座，上行背面在顶窗外侧。
  fit("front_sliding_door", "x", -730.5, 730.5);
  fit("front_sliding_door", "y", 166.5, null);
  move("front_sliding_door", 0, 0, 18);
  for (const pod of [1, 2]) {
    const base = "vis_pod" + pod + "_x_bridge__";
    fit(base + "clinical_white", "z", -221.45, null);
    fit(base + "anodized_black_deck", "z", -251.4, -221.5);
  }
  fit("vis_pod2_x_bridge__pod_shroud_black", "z", -221.45, null);
  fit("vis_pod1_x_bridge__polished_steel", "z", -221.45, 206);
  // 只把左侧板位的四个角销向板外移开。共用铝件内另有两个独立板位。
  const stops = get("vis_base_chassis__brushed_alu").children[0];
  const geometry = editableGeometry(stops.geometry);
  const points = geometry.attributes.position;
  const inverse = stops.matrixWorld.clone().invert();
  const point = new THREE.Vector3();
  for (let i = 0; i < points.count; ++i) {
    point.fromBufferAttribute(points, i).applyMatrix4(stops.matrixWorld).multiplyScalar(1000);
    if (!((point.x < -320 || (point.x > -200 && point.x < -190)) && point.y > 279)) continue;
    point.z += point.z < 80 ? -1.8 : 1.8;
    point.multiplyScalar(.001).applyMatrix4(inverse);
    points.setXYZ(i, point.x, point.y, point.z);
  }
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  stops.geometry = geometry;
  fit("vis_pod1_y_carriage__polished_steel", "z", 12.4, 27.5);
  fit("vis_pod1_y_carriage__polished_steel", "y", 480, null);
  fit("vis_mc96_plunger_manifold__polished_steel", "y", null, 665.5);
  // Keep the first bridge clear of the second carriage.
  get("pod1_x_bridge").userData.panelTravel = [.23, 0, 0];
});

deckClearances.set("tecan_fluent_evo.glb", ({ move, fit }) => {
  // 外侧升降门绕开头梁和废弃槽，双臂小车走轨道前表面。
  move("manual_safety_hood_pivot", 0, 0, 26);
  fit("waste_chute_body", "y", null, 94);
  fit("waste_chute_body", "z", 393.25, 453.5);
  move("waste_chute_collar", 0, 0, 8);
  move("waste_chute_lip", 0, 0, -7);
  fit("front_deck_ruler_decal", "x", -549, null);
  fit("rga_x_z_housing", "y", null, 611);
  fit("rga_z_column_mast", "y", 374.03, 512.48);
  // 源板巢保持原位，两盒连同共用轨道一起向左换位。
  for (const name of ["diti_carrier_rail", "diti_box_blue_base", "diti_box_blue_wafer",
    "diti_box_green_base", "diti_box_green_wafer"])
    move(name, -20, 0, 0);
  for (const arm of ["fca", "rga"]) {
    move(arm + "_x_rear_truck", 0, 0, 45.4);
    fit(arm + "_x_cantilever_arm", "z", -76.6, null);
  }
  fit("fca_x_front_shroud", "z", 171.5, null);
  fit("fca_x_front_shroud", "y", null, 595.95);
  fit("fca_x_cantilever_arm", "x", null, -330);
  move("fca_z_guide_mast", 38.5, 0, -5);
});

deckClearances.set("carterra_lsa_lsaxt.glb", ({ move, fit }) => {
  fit("Deck_ReagentBlock", "y", 157.002, 213.991);
  // 三个固定板位的角夹在板裙前后留约 0.2 mm，并避开相邻板巢及中间滑台。
  for (const [slot, x] of [[1, -64], [3, 128], [4, 218]]) {
    for (const side of ["+", "-"]) {
      const clip = "Deck_Plate_Pos" + slot + "_Clip_" + side + "004_";
      fit(clip + "+007", "z", null, 101.8);
      fit(clip + "-007", "z", 228.2, null);
      for (const end of ["+007", "-007"])
        fit(clip + end, "x", side === "-" ? x - 44.7 : null, side === "+" ? x + 44.7 : null);
    }
  }
  move("front_acrylic_door", 0, 0, 10.5);
  // 保留完整底壳和原有板台相对位姿，将横移轨道及其驱动一体抬高。
  fit("StageX_CarriageBase", "y", 129.1, null);
  for (const side of ["Left", "Right"])
    fit("Bay_" + side + "FrontMask", "z", 263, null);
  for (const bar of ["StageX_FrontBar", "StageX_RearTieBar"])
    fit(bar, "y", 130.5, null);
  for (const name of ["deck_stage_x", "Int_XLeadscrew", "Int_XRail_-0105", "Int_XRail_-0225",
    "Int_XRailBlock_+0285", "Int_XRailBlock_-0205", "Int_XMotor_Coil", "Int_XMotor_NEMA23"])
    move(name, 0, 18, 0);
  fit("Bay_LeftWall", "x", -159.3, -147.5);
  fit("Bay_LeftWall", "z", -18.95, null);
  fit("Bay_TunnelRoof_L", "x", -241, -159.32);
  fit("Bay_TunnelRoof_L", "z", -18.95, null);
  fit("Left_CPC_FrameBridge", "x", null, -256.2);
  move("sensor_chip_latch", 0, 0, 33);
  for (const side of ["+", "-"])
    fit("Bay_LatchTab_" + side + "0011", "y", 361.5, null);
});

deckClearances.set("integra_viaflo_96.glb", ({ move, fit }) => {
  // 留出立柱双导槽和底座滑槽，头罩绕右后外角向外旋转。
  for (const part of ["Col_FrontApron", "Col_FrontPilaster_-1", "Col_FrontPilaster_1", "Col_FrontSlotTrack_+0052", "Col_FrontSlotTrack_-0052"])
    fit(part, "z", null, -28);
  for (const part of ["Head_Shroud_LowerLeft", "Head_Shroud_UpperLeft", "Head_Shroud_UpperRight", "Head_Shroud_UpperTop", "Internal_Head_BackWall", "Internal_Head_TopBridge", "Internal_Head_ZCarriageBlock"])
    fit(part, "z", -27.5, null);
  fit("Col_FrontApron", "x", -35, 35);
  fit("Head_DeckLED_Strip", "z", -27, -16.1);
  for (const x of ["+0056", "-0056"])
    for (const z of ["+0036", "-0036"])
      fit("Internal_Head_GuideRod_" + x + "_" + z, "y", null, 465.99);
  for (const side of ["+", "-"]) {
    const b = "Internal_Head_ZLinearBush_" + side + "0052";
    fit(b, "z", -35.7, -27.51);
    fit(b, "x", side === "+" ? 40 : -55, side === "+" ? 55 : -40);
    const strip = "Col_FrontSlotTrack_" + side + "0052";
    fit(strip, "x", side === "+" ? 35.5 : -39.5, side === "+" ? 39.5 : -35.5);
  }
  fit("Internal_Head_ZNutBoss", "z", -58.7, -35.71);
  for (const x of ["-016", "000", "016"])
    for (const z of ["003", "012"])
      fit("Internal_Base_Rib_" + x + "_" + z, "y", null, 33);
  fit("Internal_Col_XSledPlate", "z", -113.5, -64.5);
  fit("Internal_Col_XSledPlate", "y", 52, null);
  fit("Base_Shroud_XSlotSeal", "y", 45, 49);
  fit("Base_Shroud_XSlotSeal", "z", -98, -70);
  fit("Internal_Head_ZNutBoss", "x", -45.5, 45.5);
  for (const x of ["-005", "005"])
    for (const z of ["-003", "003"]) {
      const b = "Internal_Col_XBear_" + z + "_" + x;
      fit(b, "y", 51.2, 54.6);
      fit(b, "z", z === "003" ? -122 : -69, z === "003" ? -99 : -42);
    }
  move("manual_head_cover", 9.5, 0, 17.5);
  fit("HeadCover_Panel", "z", -26.5, 100);
  fit("HeadCover_Panel", "x", 63.5, 81);
  fit("HeadCover_Panel", "y", null, 401.5);
  move("HeadCover_KnobCap", -9.5, 0, -17.5);
  move("HeadCover_KnobStem", -9.5, 0, -17.5);
  fit("Head_Shroud_LowerBottom", "x", null, 63);
  fit("Head_Shroud_LowerFront", "x", null, 63);
});

deckClearances.set("telesis_bioxp_9600.glb", ({ get, editableGeometry }) => {
  // 原资产按材质合批。局部修形只作用于原模型参考坐标的对应区域。
  const clamp = a => Math.max(0, Math.min(1, a));
  const cover = [-485, 485].map(x => [x, 636, 45, 44, 5.2, 3.05, 24]);
  const cycler = [[-55, 319, -203, 88, 4.2, 2.55, 20]];
  function shape(name, fn) {
    const n = get(name).children[0], g = editableGeometry(n.geometry), p = n.geometry.attributes.position;
    const inv = n.matrixWorld.clone().invert(), point = new THREE.Vector3();
    const pos = g.attributes.position;
    for (let i = 0; i < p.count; i++) {
      point.fromBufferAttribute(p, i).applyMatrix4(n.matrixWorld).multiplyScalar(1000);
      fn(point, point.x, point.y, point.z);
      point.multiplyScalar(.001).applyMatrix4(inv);
      pos.setXYZ(i, point.x, point.y, point.z);
    }
    // 保留原来的硬边拆点，仅对变形网格重算法线。量化后零面积的
    // 孤立三角仍沿用原法线，避免零向量写回。
    const before = g.attributes.normal;
    const after = new THREE.BufferAttribute(new Float32Array(3 * p.count), 3);
    g.setAttribute("normal", after);
    g.computeVertexNormals();
    for (let i = 0; i < p.count; i++) {
      if (point.fromBufferAttribute(after, i).lengthSq() < .5 ||
        (pos.getX(i) === p.getX(i) && pos.getY(i) === p.getY(i) && pos.getZ(i) === p.getZ(i)))
        after.setXYZ(i, before.getX(i), before.getY(i), before.getZ(i));
    }
    if (name === "chassis_base__brushed_alu")
      rebuildHinges(n, g, false, [...cover, ...cycler]);
    if (name === "front_hood__chrome")
      rebuildHinges(n, g, true, cover);
    if (name === "cycler_heated_lid__brushed_alu")
      rebuildHinges(n, g, true, cycler);
    g.computeBoundingBox();
    g.computeBoundingSphere();
    n.geometry = g;
  }
  const strut = (p, x, y, z) => {
    if (Math.abs(x) > 555 && z > 65 && z < 242 && y > 330 && y < 535)
      p.x -= 8 * Math.sign(x);
  };
  // Enlarge the five pocket openings locally and match each floor
  // to the unchanged, decoded carrier. Leave 1 micron for float rounding.
  const seat = name => new THREE.Box3().setFromObject(get(name), true).min.y * 1000;
  const input = seat("chassis_base__input_magenta");
  const tubes = seat("chassis_base__polystyrene_clear");
  const reaction = seat("cycler_reaction_plate__plate_white");
  const output = seat("dna_output_plate__polystyrene_clear");
  const cartridge = seat("reagent_cartridge__cartridge_white");
  // Register both cartridge cover layers against their mounting surfaces.
  get("reagent_cartridge__brushed_alu").position.y += .000377;
  get("reagent_cartridge__decal_barcode").position.y += .000604;
  const pocket = (p, x, y, z, cx, cz, bottom, relief = .5) => {
    const dx = x - cx, dz = z - cz;
    if (Math.abs(dx) > 66 || Math.abs(dz) > 45 || y < bottom - 3 || y > bottom + 25) return;
    p.x += Math.sign(dx) * relief;
    p.z += Math.sign(dz) * relief;
    if (y < bottom + 1) p.y = bottom - .001;
  };
  shape("chassis_base__charcoal_dark", (p, x, y, z) => {
    if (x < -380 && z > 40)
      pocket(p, x, y, z, -455, z < 155 ? 95 : 225, input, 1.6);
    if (Math.abs(x + 55) < 100 && Math.abs(z + 135) < 81 && y > 275)
      p.y -= .5;
    if (Math.abs(x - 395) < 84 && z > -218 && z < 58 && y > 245)
      p.y = 245 + (y - 245) * (264.99 - 245) / (268.98 - 245);
  });
  shape("chassis_base__brushed_alu", (p, x, y, z) => {
    strut(p, x, y, z);
    pocket(p, x, y, z, -55, -135, reaction);
    pocket(p, x, y, z, 395, -155, output);
    pocket(p, x, y, z, 395, -5, cartridge, 1);
  });
  for (const finish of ["chrome", "piano_black"])
    shape("chassis_base__" + finish, strut);
  shape("chassis_base__charcoal_shell", (p, x, y, z) => {
    if (x > -141 && x < -29 && z > -22 && z < 30 && y > 244 && y < 272)
      p.y = 245 + (y - 245) * (tubes - 245) / (271.01 - 245);
    p.z -= 12 * clamp(z / 60) * clamp((y - 520) / 85);
  });
  const drawer = (p, x, y, z) => {
    p.z += 56 * clamp((150 - z) / 140);
    if (y < 45)
      p.y = 45 - (45 - y) * .46;
  };
  shape("tip_drawer__brushed_alu", drawer);
  shape("tip_drawer__charcoal_dark", drawer);
  shape("tip_drawer__charcoal_shell", drawer);
  shape("chassis_base__rubber", (p, x, y, z) => {
    if (z > -95 && x > 60 && x < 264 && y > 42 && y < 85) {
      p.x += 89 * clamp((z + 90) / 74);
      p.y += 15 * clamp((z - 55) / 58);
    }
  });
  // 把手背板和铭牌一起贴合主罩下槛的斜面。
  const grip = (p, x, y, z) => {
    p.y += 13.65;
    p.z += 26.596 + .043 * (y - 275) + .00075 * (x - 76);
  };
  shape("front_hood__brushed_alu", grip);
  shape("front_hood__decal_handle", grip);
  shape("front_hood__hood_glass", (p, x, y, z) => {
    if (Math.abs(x) > 580) {
      const lo = x > 0 ? 394 : 294, base = x > 0 ? 427.9 : 305.1;
      const bottom = y < lo + 1, top = y > 599, back = z < 73, front = z > 339;
      p.y = bottom ? base : top ? 595.85 : y < 500 ? base + 15 : 580.85;
      p.z = back ? 94.72 : front ? 325.9 : z < 200 ? 110 : 311;
    } else {
      p.x *= .9925;
      p.y = y + (17.6 + 19 * clamp((x - 160) / 90)) * clamp((521 - y) / 128) - 6.05 * clamp((y - 510) / 68);
      p.z -= .096 * (p.y - y);
    }
  });
  shape("front_hood__charcoal_shell", (p, x, y, z) => {
    p.y += (7 + 30 * clamp((x - 165) / 100)) * clamp((518 - y) / 149);
    p.z += 24 * clamp((160 - z) / 119);
  });
  shape("front_hood__chrome", (p, x, y, z) => {
    if (z > 300)
      p.y += x > 0 ? 25 : 7;
  });
  shape("cycler_heated_lid__brushed_alu", (p, x, y, z) => { if (z > -181)
    p.y += .65; });
  shape("cycler_heated_lid__charcoal_shell", (p, x, y, z) => {
    p.z += 16 * (-70 - z) / 134;
    if (z < -200 && Math.abs(x + 55) < 64 && y < 325)
      p.z = -188;
    p.y += 2.682 * (340 - y) / 26;
  });
});

deckClearances.set("unchained_labs_big_tuna.glb", ({ trim }) => {
  trim("Hood_Crown_Front", "y", .977, 1300);
  for (const side of ["L", "R"])
    trim("ChamberLid_Skirt" + side, "z", .966, 94);
});

deckClearances.set("mermade_192e.glb", ({ trim }) => {
  const body = "mermade_192e__body", lid = "mermade_192e__lid";
  trim(body + "Front_Deck_Header", "z", .37, 232);
  trim(body + "Chamber_Mid_Transom", "y", .9, 126);
  trim(lid + "Top_Lid_Shell", "z", .986, 248);
  for (const side of ["Left", "Right"]) {
    trim(body + "Lid_Hinge_Base_" + side, "z", .32, -252);
    const arm = lid + "Lid_Hinge_Arm_" + (side === "Left" ? "-360" : "360");
    trim(arm, "z", .75, -230);
    trim(arm, "y", .78, 606);
  }
});

deckClearances.set("revvity_labchip_gxii_touch.glb", ({ get, trim, fit }) => {
  // Fit the nest under the cartridge, not through its underside.
  const bottom = new THREE.Box3().setFromObject(get("labchip_cartridge"), true).min.y;
  fit("Bay_ChipNestFrame", "y", 167.983, bottom * 1000 - .001);
  trim("chip_bay_door", "z", 1, 0, 10);
  trim("chip_clamp_lid", "z", 1, 0, 6);
  // 夹盖铰链前移时，保持镜头和流路块的闭合对中位置。
  for (const n of get("chip_clamp_lid").children) {
    if (/^Clamp_(Copper|Fluidic|Lens|Manifold)/.test(n.name))
      n.position.z -= .006;
  }
  trim("Clamp_Plate", "z", .912, 190);
  trim("Bay_RightWall", "x", .93, 199.5);
  for (const part of ["Clamp_Plate", "Clamp_FrontRail"])
    trim(part, "x", 209 / (part === "Clamp_Plate" ? 226 : 214), 77.5);
});

deckClearances.set("waters_halo_aura_plus.glb", ({ get, trim }) => {
  trim("manual_service_cover", "z", 1, 0, -6);
  trim("Drawer_MainSled", "x", .96, 0);
  trim("Drawer_MainSled", "y", .75, 59);
  trim("Int_SMPS_24V", "x", .76, 87, 2.5);
  for (const rail of ["Drawer_XRail_86", "Drawer_XRail_95"])
    trim(rail, "y", .75, 57.8);
  // Clear the door jamb before starting the transverse stroke.
  get("plate_stage_y").userData.panelTravel = [0, 0, .183];
});
