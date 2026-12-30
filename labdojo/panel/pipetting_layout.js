// Resolve the installed model once, then place only confirmed carriers from
// each observer frame. No screen coordinates, instrument commands or fake moves.

function releasePlate(plate) {
  plate.removeFromParent();
  const materials = new Set();
  plate.traverse(node => {
    if (node.isMesh) {
      node.geometry.dispose();
      materials.add(node.material);
    }
  });
  for (const m of materials) m.dispose();
}

// The named surface may be inside a rotated or scaled moving carriage. Measure
// the pristine mesh in panel coordinates, then bind back into the carriage frame.
export function bindDeck(model, profile, { Box3, Group, Matrix4, Vector3 }, size) {
  const nodes = new Map(), seats = new Map(), hidden = new Map();
  model.updateWorldMatrix(true, true);
  model.traverse(n => nodes.set(n.name, nodes.has(n.name) ? null : n));
  for (const [key, spec] of Object.entries(profile.seats)) {
    const anchor = nodes.get(spec.example || spec.node);
    if (!anchor) throw Error("Missing or ambiguous deck anchor " + key);
    const box = new Box3().setFromObject(anchor, true);
    if (box.isEmpty()) throw Error("Empty deck anchor " + key);
    const point = box.getCenter(new Vector3());
    point.y = (spec.example || spec.bottom ? box.min : box.max).y;
    if (spec.offset_mm) point.addScaledVector(new Vector3(...spec.offset_mm), .001);
    for (const other of seats.values()) {
      if (Math.abs(other.point.x - point.x) < size[0] && Math.abs(other.point.z - point.z) < size[2]) {
        throw Error("Overlapping deck positions " + key);
      }
    }
    const parent = spec.example || spec.adapter ? anchor.parent : anchor;
    const holder = new Group();
    holder.name = "session-seat-" + key;
    holder.matrixAutoUpdate = false;
    holder.matrix.copy(parent.matrixWorld).invert().multiply(new Matrix4().makeTranslation(point));
    const cover = spec.cover && nodes.get(spec.cover);
    if (spec.cover && !cover) throw Error("Missing or ambiguous site marking " + key);
    seats.set(key, { spec, holder, parent, point, cover, initial: cover?.visible });
    if (spec.example) hidden.set(anchor, anchor.visible);
  }
  for (const name of profile.hide || []) {
    const node = nodes.get(name);
    if (!node) throw Error("Missing or ambiguous display prop " + name);
    hidden.set(node, node.visible);
  }
  // A simulated extension borrows the original empty support, never its
  // illustrated plate. Clones share the instrument buffers, not their lifetime.
  for (const { spec, holder } of seats.values()) {
    if (!spec.adapter) continue;
    const [from, prefix] = spec.adapter;
    const origin = seats.get(from).point;
    // A named fixture can be an Object3D around anonymous GLB primitives.
    const parts = new Set();
    for (const [name, node] of nodes) {
      if (name.startsWith(prefix)) node?.traverse(child => { if (child.isMesh) parts.add(child); });
    }
    for (const part of parts) {
      const copy = part.clone(false);
      copy.matrixAutoUpdate = false;
      copy.matrix.makeTranslation(-origin.x, -origin.y, -origin.z).multiply(part.matrixWorld);
      holder.add(copy);
    }
    if (!holder.children.length) throw Error("Missing deck adapter " + prefix);
  }
  for (const node of hidden.keys()) node.visible = false;
  for (const { parent, holder } of seats.values()) parent.add(holder);
  return {
    seats,
    dispose() {
      for (const { holder, plate, cover, initial } of seats.values()) {
        if (cover) cover.visible = initial;
        if (plate) releasePlate(plate);
        holder.removeFromParent();
      }
      for (const [node, visible] of hidden) node.visible = visible;
    },
  };
}

export function mountDeck(stage, profile, three, labware, template) {
  const size = labware.SBS96_SIZE_M;
  const mount = bindDeck(stage.model, profile, three, size);
  function sync(occupied) {
    for (const [key, seat] of mount.seats) {
      const entry = occupied.get(key);
      if (seat.cover) seat.cover.visible = seat.initial && !entry;
      const format = entry && (entry.plate.rows === 8 && entry.plate.columns === 12 ? "96" : "sbs");
      if (seat.format !== format) {
        if (seat.plate) releasePlate(seat.plate);
        seat.format = format;
        seat.plate = format && labware.makeSbs96Plate(format === "96" ? template : null, {
          color: 0xcee3ff, bottomColor: 0x3b6195,
        });
        if (seat.plate) seat.holder.add(seat.plate);
      }
      if (seat.plate) seat.plate.userData.plateId = entry.id;
    }
    stage.drawSoon();
  }
  return { ...mount, sync };
}
