// Plan coordinates are x and z in mm on the installed deck, viewed from the
// front. Keep the 2D view independent of the WebGL renderer and its resources.
// check_pipetting_layout.mjs compares the centres against the decoded models.
import { t } from "./i18n.js";

const width = 127.76, depth = 85.48;  // SBS footprint
const flex = {
  view: [-413, -329, 850, 658], draw: flexBase,
  sites: Object.fromEntries([..."ABCD"].flatMap((row, r) =>
    [1, 2, 3].map(c => [row + c, [-230 + 180 * (c - 1), -210 + 140 * r]]))),
};
const plans = {
  liquid_handler: flex, liquid_handler_8ch: flex, liquid_handler_96: flex,
  hamilton_microlab_star: {
    view: [-801, -244, 1602, 746], draw: starBase,
    sites: { L1: [270, -65], L2: [270, 40], L3: [270, 145], L4: [270, 250], R4: [405, 250] },
    sides: { L2: "right" },
    legacy: { deck_1: "L2", deck_2: "L3", deck_3: "L4", deck_4: "R4" },
  },
  beckman_biomek_i5_i7: {
    view: [-777, -296, 1554, 709], draw: biomekBase,
    sites: { L: [-260, 80], C: [0, 80], R: [260, 80], 20: [-127, 235], 30: [174, 235] },
    sides: { L: "top", C: "top", R: "top" },
    legacy: { deck_1: "L", deck_2: "C", deck_3: "R" },
  },
  tecan_fluent_evo: {
    view: [-730, -214, 1460, 687], draw: fluentBase,
    sites: { A: [80, 105], B: [440, 105], F1: [80, 250], F2: [260, 260], F3: [440, 250] },
    sides: { F2: "bottom" },
    legacy: { deck_3: "F1", deck_4: "F3" }, extensions: ["F1", "F2", "F3"],
  },
  integra_viaflo_96: {
    view: [-224, -148, 448, 309], draw: viafloBase,
    sites: { A: [-82, 28], B: [82, 28] }, legacy: { stage_a: "A", stage_b: "B" },
  },
  spt_dragonfly_discovery: {
    view: [-225, -157, 450, 434], draw: dragonflyBase,
    sites: { STAGE: [-98, 52], RIGHT: [98, 52], FEED: [0, 164] },
    legacy: { source_deck: "FEED", target_deck_1: "STAGE", target_deck_2: "RIGHT" },
    extensions: ["FEED", "RIGHT"],
  },
  spt_mosquito_hv: {
    view: [-413, -162, 826, 486], draw: mosquitoBase,
    sites: { S1: [-292, 176], S2: [-146, 176], S3: [0, 176], S4: [146, 176] },
    legacy: { deck_1: "S1", deck_2: "S2", deck_3: "S3", deck_4: "S4" },
  },
};

// Labels are bound by the observed port, never by occupancy or array order.
// Older observations only identify a few sites by name and use fixed supports.
export function resolvePlan(station, profile) {
  const plan = plans[station.asset];
  if (!plan || !profile?.seats) return null;
  const [left, top, w, h] = plan.view, seats = new Map();
  for (const [key, slot] of Object.entries(station.slots)) {
    const spec = profile.seats[key];
    const site = spec?.label ?? plan.legacy?.[key];
    if (!spec || !Object.hasOwn(plan.sites, site) || seats.has(site)
      || (slot.site != null && slot.site !== spec.label)) return null;
    const [x, z] = plan.sites[site];
    const rect = [(x - width / 2 - left) / w, (z - depth / 2 - top) / h, width / w, depth / h];
    // In the compact drawing a side label can obscure the next free socket.
    // Keep vertically adjacent Flex plates labelled on their outside edges.
    const side = plan === flex ? (Object.values(profile.seats).some(other =>
      plan.sites[other.label]?.[0] === x && plan.sites[other.label][1] === z - 140) ? "bottom" : "top")
      : plan.sides?.[site] ?? spec.side;
    seats.set(site, { key, spec, rect, side });
  }
  return { ...plan, seats };
}

function svg(parent, tag, attrs, cls) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  if (cls) node.setAttribute("class", cls);
  for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
  parent?.append(node);
  return node;
}

// Structural parts use their centre and size, in the same units as the sites.
function box(parent, x, z, w, h, cls = "deck-fixture", rx = 5) {
  return svg(parent, "rect", { x: x - w / 2, y: z - h / 2, width: w, height: h, rx }, cls);
}
function line(parent, d, cls = "deck-line") {
  return svg(parent, "path", { d }, cls);
}
function text(parent, x, z, value, cls) {
  svg(parent, "text", { x, y: z }, cls).textContent = value;
}
function rack(parent, x, z) {
  const g = svg(parent, "g", { transform: `translate(${x} ${z})` });
  box(g, 0, 0, 118, 78);
  // A rack symbol identifies hardware, without implying a remaining tip count.
  line(g, "M-44 -22h88M-44 -7h88M-44 8h88M-44 23h88", "deck-rack");
}
function unavailable(parent, x, z, w, h, label) {
  const g = svg(parent, "g", {}, "deck-inactive");
  box(g, x, z, w, h);
  line(g, `M${x - w / 2 + 5} ${z + h / 2 - 5}l${w - 10} ${10 - h}`);
  text(g, x, z, label, "deck-label");
}

function flexBase(g) {
  box(g, -70, 0, 638, 606, "deck-bed", 14);
  for (const [r, row] of [..."ABCD"].entries()) {
    const z = -210 + r * 140;
    text(g, -352, z, row, "deck-axis");
    if (r) line(g, `M-312 ${z - 70}h520`);
    unavailable(g, 335, z, 148, 105, row + "4");
  }
  for (const x of [-140, 40]) line(g, `M${x} -274v540`);
}
function starBase(g) {
  box(g, 0, 95, 1548, 560, "deck-bed", 18);
  for (const x of [-382, -248, -112, 22]) {
    box(g, x, 105, 132, 485, "deck-rail");
    for (const z of [-35, 60, 155, 250]) rack(g, x, z);
  }
  box(g, 146, 105, 104, 480, "deck-rail");
  for (const x of [110, 134, 158, 182]) box(g, x, 230, 16, 140);
  for (const x of [270, 405]) box(g, x, 105, 135, 485, "deck-rail");
  for (const z of [-85, 10, 105, 201]) line(g, `M344 ${z}h122`);
  for (const z of [55, 245]) {
    box(g, 529, z, 112, 155);
    box(g, 529, z, 88, 130, "deck-rail");
  }
  box(g, -685, 180, 112, 155);
  box(g, -685, 180, 88, 132, "deck-inlet");
  line(g, "M-679 411h1358M-679 442h1358");
  box(g, 690, 356, 98, 114);
}
function biomekBase(g) {
  box(g, 0, 45, 1484, 634, "deck-bed", 18);
  // Keep the etched registration lines distinct from the five installed sites.
  for (let i = 0; i < 10; i++) {
    const x = -653.75 + i * 150.5;
    line(g, `M${x} -238v566`, "deck-guide");
  }
  for (let z = -213; z < 350; z += 112) line(g, `M-709 ${z}h1418`, "deck-guide");
  for (const x of [-600, -430, -260, -90, 80]) rack(g, x, -65);
  for (const x of [-600, -430, 430, 595]) rack(g, x, 80);
  box(g, -430, 215, 124, 82);
  for (let i = 1; i < 6; i++) line(g, `M${-492 + 20.6 * i} 181v68`);
}
function fluentBase(g) {
  box(g, 0, 95, 1400, 570, "deck-bed", 16);
  line(g, "M-653 -116h1306M-653 338h1306", "deck-guide");
  box(g, -365, 105, 245, 255);
  box(g, -310, 105, 126, 84, "deck-rail");
  box(g, -65, 105, 136, 340, "deck-rail");
  for (const z of [25, 155]) rack(g, -65, z);
  box(g, 265, 120, 28, 148);
  box(g, -610, 373, 105, 68, "deck-inlet");
}
function viafloBase(g) {
  box(g, 0, 0, 420, 290, "deck-bed", 13);
  box(g, 0, -84, 380, 28, "deck-rail");
  line(g, "M-179 -84h358");
  for (const x of [-82, 82]) box(g, x, 28, 148, 104, "deck-rail");
  for (const x of [30, 134]) box(g, x, 28, 16, 108, "deck-fixture", 2);
}
function dragonflyBase(g) {
  box(g, 0, 54, 420, 405, "deck-bed", 28);
  box(g, 0, -96, 348, 96, "deck-rail", 10);
  line(g, "M-155 -109h310M-155 -83h310");
  box(g, -98, 17, 58, 118, "deck-fixture");
  box(g, 132, 152, 78, 70);
  box(g, 132, 152, 62, 54, "deck-inlet");
}
function mosquitoBase(g) {
  box(g, 0, 18, 283, 298, "deck-bed", 16);
  for (const x of [-68, 68]) box(g, x, -15, 52, 180, "deck-rail");
  box(g, 0, -2, 44, 196);
  box(g, 0, 176, 790, 115, "deck-bed", 9);
  unavailable(g, 292, 176, 132, 94, "S5");
}

function drawPlate(g, { plate, id }, display, selected) {
  const body = box(g, 0, 0, width, depth, "deck-plate", 4);
  body.dataset.plate = id;
  if (selected) body.classList.add("deck-selected");
  const pitch = Math.min(108 / plate.columns, 72 / plate.rows);
  const r = pitch * .33;
  for (let row = 0; row < plate.rows; row++) {
    for (let col = 0; col < plate.columns; col++) {
      const pos = String.fromCharCode(65 + row) + (col + 1);
      const cx = pitch * (col - (plate.columns - 1) / 2);
      const cy = pitch * (row - (plate.rows - 1) / 2);
      const { colors, description, source, target } = display.well(id, pos);
      const dot = svg(g, "circle", { cx, cy, r, fill: colors[0] || "#d5dfed" });
      dot.dataset.well = pos;
      dot.dataset.address = id + " · " + pos;
      dot.ariaLabel = description;
      if (colors.length > 1) {
        const point = k => {
          const a = 2 * Math.PI * k / colors.length;
          return [cx + r * Math.sin(a), cy - r * Math.cos(a)].join(" ");
        };
        for (let i = 1; i < colors.length; i++) {
          svg(g, "path", { d: `M${cx} ${cy}L${point(i)}A${r} ${r} 0 0 1 ${point(i + 1)}Z`, fill: colors[i] }, "deck-sector");
        }
      }
      if (source || target) {
        svg(g, "circle", { cx, cy, r: pitch * .435, "stroke-width": pitch * .16,
          stroke: target ? "var(--target)" : "var(--source)", fill: "none" }, "deck-sector");
      }
    }
  }
}

export function drawPlan(plan, { station, occupied, current, display }) {
  const root = svg(null, "svg", { viewBox: plan.view.join(" "), "aria-hidden": "true" }, "pipe-diagram");
  root.dataset.asset = station.asset;
  root.style.setProperty("--deck-type", Math.min(34, plan.view[2] * .031) + "px");
  plan.draw(root);
  for (const [site, [x, z]] of Object.entries(plan.sites)) {
    const seat = plan.seats.get(site);
    const g = svg(root, "g", { transform: `translate(${x} ${z})`, "data-site": site }, "deck-site");
    const entry = seat && occupied.get(seat.key);
    const slot = seat && station.slots[seat.key];
    if (seat) g.dataset.slot = seat.key;
    if (plan.extensions?.includes(site)) g.classList.add("deck-extension");
    const unknown = slot && (!slot.confirmed || (slot.carrier && !entry));
    if (unknown) g.classList.add("deck-unconfirmed");
    box(g, 0, 0, 133, 94, "deck-nest");
    if (entry) {
      drawPlate(g, entry, display, current?.[0] === entry.id);
    } else {
      line(g, "M-63 -29v-14h14M49 -43h14v14M63 29v14h-14M-49 43h-14v-14", "deck-corners");
      text(g, 0, 0, unknown ? "?" : site, "deck-label");
    }
    svg(g, "title", {}).textContent = site + (entry ? " · " + entry.id :
      unknown ? t(" · 位置未确认", " · Unconfirmed") : seat ? t(" · 空板位", " · Empty slot") : "");
  }
  return root;
}
// Compact, marker-only version of the same physical sites. A thumbnail must not
// draw a plate when a port is unconfirmed, or allocate a second per-well map.
export function drawThumbnail(plan, occupied, op) {
  const root = svg(null, "svg", { "aria-hidden": "true" }, "pipe-thumb");
  if (!plan) {
    root.setAttribute("viewBox", "0 0 56 40");
    line(root, "M16 12l8 8-8 8M28 28h12", "pipe-prompt");
    return root;
  }
  const sites = Object.entries(plan.sites);
  const xs = sites.map(([, p]) => p[0]), zs = sites.map(([, p]) => p[1]);
  const x0 = Math.min(...xs) - 72, z0 = Math.min(...zs) - 50;
  root.setAttribute("viewBox", [x0, z0, Math.max(...xs) + 72 - x0, Math.max(...zs) + 50 - z0].join(" "));
  const active = new Set(op.pairs.flatMap(p => [p.source[0], p.target[0]]));
  if (op.carrier) active.add(op.carrier);
  for (const [site, [x, z]] of sites) {
    const key = plan.seats.get(site)?.key;
    const plate = occupied.get(key)?.id;
    const mark = box(root, x, z, width, depth, "pipe-socket", 10);
    mark.dataset.site = site;
    if (plate) mark.dataset.plate = plate;
    if (op.changed?.[key] || active.has(plate)) mark.classList.add("pipe-touched");
  }
  return root;
}
