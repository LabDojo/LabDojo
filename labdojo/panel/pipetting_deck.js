// Both deck views use the same snapshot and confirmed port assignments.
import { drawPlan, resolvePlan } from "./pipetting_plan.js";
import { t } from "./i18n.js";

export function locatedPlates(station, plates) {
  const occupied = new Map();
  const slots = Object.entries(station.slots);
  for (const [key, { carrier, confirmed }] of slots) {
    if (!carrier || !confirmed || !Object.hasOwn(plates, carrier)) continue;
    const plate = plates[carrier];
    if (plate.port !== station.id + "." + key || slots.some(([other, s]) => other !== key && s.carrier === carrier)) continue;
    occupied.set(key, { id: carrier, plate });
  }
  return occupied;
}

export function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

export function slotName(id, seat) {
  if (seat?.label) return slotName(id) + " · " + seat.label;
  if (id === "source" || id === "source_deck") return t("来源板位", "Source");
  if (id === "destination") return t("目标板位", "Destination");
  return id.replace(/^target_deck_/, t("目标板位 ", "Target "))
    .replace(/^deck_/, t("板位 ", "Deck ")).replace(/^stage_(.)/, (_, c) => t("平台 ", "Stage ") + c.toUpperCase());
}

function supplyName(kind) {
  return ({
    hamilton_core_tips: t("CO-RE 吸头", "CO-RE tips"),
    biomek_pipette_tips: t("Biomek 吸头", "Biomek tips"),
    tecan_dti_tips: t("DiTi 吸头", "DiTi tips"),
    integra_griptips: "GRIPTIPS",
    mosquito_hv_spool_tips: t("卷带吸头", "Spool tips"),
    dragonfly_pd_syringes: t("正排量注射器", "PD syringes"),
  })[kind] || kind || t("吸头预算", "Tip budget");
}

export function renderStation(host, station) {
  const meta = el("div", null, "pipe-id");
  meta.append(el("span", station.id));
  const flag = station.shield_open ? t("护罩已开", "Guard open")
    : station.state === "idle" ? t("空闲", "Idle") : station.state;
  meta.append(el("span", flag, station.shield_open ? "pipe-blocked" : ""));
  const stats = el("dl", null, "group");
  function row(key, value, title) {
    const line = el("div", null, "row");
    if (title) line.title = title;
    line.append(el("dt", key), el("dd", value));
    stats.append(line);
  }
  const slots = Object.values(station.slots);
  const occupied = slots.filter(s => s.carrier).length;
  row(station.channels + t(" 通道", " channels"), t("已占板位 ", "Occupied ") + occupied + " / " + slots.length);
  const used = station.supplies_used ?? station.tip_charges;
  const usage = [];
  if (used != null) usage.push(t("已用 ", "Used ") + used);
  if (station.consumables != null) usage.push(t("剩余 ", "Left ") + station.consumables.toLocaleString());
  if (usage.length) row(supplyName(station.supply_kind), usage.join(" · "),
    station.supply_kind || t("按指令回执累计扣减，未提供吸头架余量。", "Cumulative debit from receipts. Rack inventory is unavailable."));
  host.replaceChildren(meta, stats);
}

export function renderOverview(host, { state, selected, display, name, choose }) {
  host.replaceChildren(...state.stations.map(station => {
    const card = el("button", null, "material-thin");
    card.type = "button";
    card.dataset.station = station.asset;
    card.setAttribute("aria-pressed", String(station.asset === selected));
    const slots = Object.entries(station.slots);
    const occupied = locatedPlates(station, state.plates);
    const last = state.events.find(e => e.seq <= state.revision && e.operations.some(op => op.device === station.id));
    const label = el("span", name(station.asset), "pipe-bench-name");
    if (last) label.append(el("small", "#" + last.seq));
    const plan = resolvePlan(station, state.deck_layouts?.[station.asset]);
    const diagram = plan ? drawPlan(plan, { station, occupied, display })
      : el("span", t("台面图不可用", "Deck view unavailable"));
    const grid = el("span", null, "pipe-bench-plates");
    for (const [key, slot] of slots) {
      const entry = occupied.get(key);
      const blocked = slotState(slot, entry);
      const site = slot.site || state.deck_layouts?.[station.asset]?.seats?.[key]?.label;
      const title = entry?.id || blocked || t("空", "Empty");
      const preview = el("small", null, blocked ? "pipe-blocked" : "");
      preview.title = slotName(key, { label: site }) + " · " + title;
      if (site) preview.append(el("span", site + " "));
      preview.append(document.createTextNode(title));
      grid.append(preview);
    }
    card.append(label, diagram, grid);
    card.onclick = () => choose(station.asset);
    return card;
  }));
}

function slotState(slot, entry) {
  if (!slot.confirmed || (slot.carrier && !entry)) return t("位置未确认", "Unconfirmed");
  if (slot.block_reason === "sealed") return t("已封板", "Sealed");
  return slot.block_reason || "";
}

export function renderPositions(layout, deck, expanded) {
  const { station, occupied, current, select, profile } = deck;
  layout.dataset.empty = !occupied.size;
  const heading = layout.querySelector("h3");
  heading.textContent = t("台面布局", "Deck layout");
  if (station.configurable != null) {
    const status = station.customized ? t("已调整", "Custom")
      : station.configurable ? t("可配置", "Configurable") : t("固定", "Fixed");
    heading.append(el("small", status, "pipe-config"));
  }
  const toggle = layout.querySelector("#pipe-layout-zoom");
  toggle.textContent = !occupied.size ? t("孔板对照", "Compare plates")
    : expanded ? t("返回孔板", "Back to plates") : t("放大", "Expand");
  const plan = layout.querySelector("#pipe-plan");
  plan.ariaLabel = toggle.textContent + " · " + t("台面布局", "Deck layout");
  const drawing = resolvePlan(station, profile);
  const pins = layout.querySelector("#pipe-pins");
  if (drawing) {
    plan.replaceChildren(drawPlan(drawing, deck));
    pins.dataset.asset = station.asset;
    pins.style.setProperty("--plan-ratio", drawing.view[2] / drawing.view[3]);
    markPositions(pins, drawing, deck);
  } else {
    pins.replaceChildren();
    plan.replaceChildren(el("span", t("台面图不可用", "Deck view unavailable")));
  }
  const note = layout.querySelector("#pipe-model-note");
  const seats = profile?.seats || {};
  const extensions = Object.entries(seats).filter(([, s]) => s.adapter).map(([k, s]) => s.label || slotName(k));
  note.textContent = !drawing
    ? t("板位映射不可用，请查看下方列表", "Position map unavailable. See the slot list below.")
    : extensions.length
      ? t("仿真扩展位 · ", "Simulated extensions · ") + extensions.join(" / ")
      : occupied.size ? t("点击板号查看孔板", "Select a plate ID to inspect its wells")
        : t("暂无已确认的孔板", "No confirmed plates");
  const loaded = layout.querySelector("#pipe-loaded");
  const vacant = layout.querySelector("#pipe-vacant");
  const assignment = JSON.stringify([station.id, ...Object.values(station.slots).map(s => s.site)]);
  if (layout.dataset.assignment !== assignment) {
    vacant.open = station.configurable != null && (station.customized || !occupied.size);
    layout.dataset.assignment = assignment;
  }
  loaded.replaceChildren();
  const blanks = [];
  for (const [key, slot] of Object.entries(station.slots)) {
    const blocked = slotState(slot, occupied.get(key));
    const name = slotName(key, seats[key]);
    if (!slot.carrier && !blocked) {
      blanks.push(name);
      continue;
    }
    const row = el("button");
    row.type = "button";
    row.title = station.id + "." + key + (slot.site ? " · " + station.id + "." + slot.site : "");
    row.dataset.slot = key;
    row.setAttribute("aria-pressed", String(current?.[0] === slot.carrier));
    row.append(el("span", name), el("b", slot.carrier || t("空", "Empty")));
    if (blocked) row.append(el("small", blocked, "pipe-blocked"));
    row.disabled = !occupied.has(key);
    row.onclick = () => select(slot.carrier);
    loaded.append(row);
  }
  vacant.hidden = blanks.length === 0;
  vacant.querySelector("summary").textContent = t("空板位", "Empty slots") + " (" + blanks.length + ")";
  vacant.querySelector("div").textContent = blanks.join(" · ");
}

function markPositions(pins, drawing, { station, occupied, current, select }) {
  const markers = [];
  for (const [site, { key, spec, rect, side }] of drawing.seats) {
    const { carrier, confirmed } = station.slots[key];
    const entry = occupied.get(key);
    if (!confirmed || (carrier && !entry)) continue;
    const mark = el(entry ? "button" : "span", null, "pipe-pin");
    mark.dataset.slot = key;
    mark.dataset.site = site;
    mark.dataset.side = side;
    if (spec.adapter) mark.classList.add("pipe-extension");
    const [x, y, width, height] = rect;
    Object.assign(mark.style, { left: x * 100 + "%", top: y * 100 + "%", width: width * 100 + "%", height: height * 100 + "%" });
    const name = slotName(key, spec) + (spec.adapter ? t(" · 仿真扩展位", " · Simulated extension") : "");
    mark.title = name + " · " + (entry?.id || t("空", "Empty"));
    mark.setAttribute("aria-label", mark.title);
    if (entry) {
      mark.type = "button";
      mark.setAttribute("aria-pressed", String(current?.[0] === carrier));
      mark.onclick = () => select(carrier);
      const label = el("b", entry.id);
      label.prepend(el("span", site + " · "));
      mark.append(label);
    }
    markers.push(mark);
  }
  pins.replaceChildren(...markers);
}
