// The deck and sample values come from one host snapshot. No simulation runs here.
import { t, onLanguageChange } from "./i18n.js";
import { el, locatedPlates, renderPositions, renderOverview, renderStation, slotName } from "./pipetting_deck.js";
import { mountDeck } from "./pipetting_layout.js";
import { drawThumbnail, resolvePlan } from "./pipetting_plan.js";
import { commandPreview, renderRecord, returnPreview } from "./pipetting_record.js";

const instruments = new Map([
  ["liquid_handler", "Opentrons Flex 1-channel"],
  ["liquid_handler_8ch", "Opentrons Flex 8-channel"],
  ["liquid_handler_96", "Opentrons Flex 96-channel"],
  ["hamilton_microlab_star", "Hamilton Microlab STAR"],
  ["beckman_biomek_i5_i7", "Beckman Biomek i5 / i7"],
  ["tecan_fluent_evo", "Tecan Fluent / EVO"],
  ["integra_viaflo_96", "INTEGRA VIAFLO 96"],
  ["spt_dragonfly_discovery", "SPT Dragonfly Discovery"],
  ["spt_mosquito_hv", "SPT Mosquito HV"],
]);
export const isPipette = id => instruments.has(id);
const stationName = id => instruments.get(id)?.replace("-channel", t(" 通道", "-channel"));

const byId = id => document.getElementById(id);
const button = (text, click, cls) => {
  const node = el("button", text, cls);
  node.type = "button";
  node.onclick = click;
  return node;
};
const short = n => n == null ? "·" : String(Number(n.toPrecision(5)));
const volume = w => w?.volume_ul ?? 0;
const clock = time => Number(time.toFixed(3)) + " s";
const address = pair => pair.join(" · ");
const concentrationUnit = unit => unit === "nmol" ? "mM" : unit + "/µL";
const label = name => ({
  dye: t("染料", "Dye"), inert_ps_calibration_beads: t("惰性校准微珠", "Calibration beads"),
})[name] ?? name;
const colors = ["#3865bd", "#0b9992", "#9c68d6", "#c17436", "#bf527e", "#567642"];
const color = i => colors[i] || `hsl(${i * 137.508 % 360} 55% 42%)`;
const actions = () => ({
  transfer_batch: t("批量移液", "Batch transfer"), transfer_liquid: t("移液", "Transfer"),
  transfer: t("转运", "Transport"), move_carrier: t("移板", "Move plate"),
  load_plate: t("上板", "Load plate"), unload_plate: t("卸板", "Unload plate"),
  configure_deck: t("配置台面", "Configure deck"),
  "read deck": t("查看台面", "Read deck"), wait: t("等待", "Wait"),
  read: t("读取状态", "Read state"), recover: t("恢复", "Recover"),
  open_access: t("打开护罩", "Open guard"), close_access: t("关闭护罩", "Close guard"),
  reload_consumables: t("补充耗材", "Refill"),
  describe: t("查看说明", "Describe"), list: t("查询列表", "List"), task: t("查看任务", "Read task"),
  lab: t("查询实验室", "Inspect lab"), status: t("查看状态", "Status"), log: t("查看日志", "Log"),
  time: t("查询时间", "Time"), note: t("记录笔记", "Note"), submit: t("提交结果", "Submit"),
});
const changedSites = op => Object.entries(op.changed || {})
  .map(([slot, sites]) => slotName(slot) + " (" + sites.join(" → ") + ")").join(" · ");
const choices = event => event.operations.flatMap(op =>
  op.pairs.length ? op.pairs.map(pair => ({ op, pair })) : [{ op }]);
const operation = event => event.operations.find(op => op.pairs.length)
  || event.operations.findLast(op => op.device) || event.operations.at(-1);
const defaultChoice = event => {
  const first = operation(event);
  return choices(event).findIndex(({ op }) => op === first);
};
const pairsOf = (event, device) => event?.operations.filter(op => op.device === device).flatMap(op => op.pairs) || [];

// Live status queries may follow a transfer. Keep it visible only while the
// plates are still seated. A selected history step never borrows another move.
export function deckSelection(state, station, frame, index) {
  const occupied = locatedPlates(station, state.plates);
  const seated = Array.from(occupied.values(), entry => entry.id);
  const last = index == null && state.events.find(e => e.seq <= state.revision &&
    e.operations.some(op => op.device === station.id && (op.pairs.length || !op.ok || op.carrier)));
  const transfer = last && pairsOf(last, station.id).every(p =>
    seated.includes(p.source[0]) && seated.includes(p.target[0])) ? last : frame;
  const pairs = pairsOf(transfer, station.id);
  const chosen = transfer && choices(transfer)[index ?? defaultChoice(transfer)];
  const pair = chosen?.op.device === station.id ? chosen.pair : pairs[0];
  const arrival = chosen?.op.ok && chosen.op.device === station.id && seated.includes(chosen.op.carrier)
    ? chosen.op.carrier : null;
  return { occupied, seated, transfer, pairs, pair, arrival };
}

// One CLI batch may stop after an earlier transfer was already committed.
export function stepOutcome(row, { op, pair }) {
  if (!op.ok) return { value: t("失败", "Failed"), note: op.error };
  return {
    value: pair ? short(pair.set_volume_ul) + " µL" : t("完成", "Done"),
    note: row.ok === false ? t("本项完成，批次中断", "Step completed, batch stopped") : "",
  };
}

// A history selection is frozen at the end of a command. Rewind only the changes
// newer than that command, without sending anything back to the session.
function rewindDeck(state, row) {
  for (const [id, old] of Object.entries(row.previous_locations)) Object.assign(state.plates[id], old);
  Object.assign(state.deck_layouts, row.previous_deck_layouts);
  state.stations = state.stations.map(s => row.previous_stations.find(old => old.id === s.id) || s);
}

export function frameAt(live, event) {
  const state = { ...live, plates: structuredClone(live.plates), deck_layouts: { ...live.deck_layouts },
    time_s: event.time_s, revision: event.seq };
  for (const row of live.events) {
    if (row.seq === event.seq) break;
    for (const [id, wells] of Object.entries(row.changes)) {
      for (const [pos, old] of Object.entries(wells)) {
        if (old) state.plates[id].wells[pos] = old;
        else delete state.plates[id].wells[pos];
      }
    }
    rewindDeck(state, row);
  }
  return state;
}

function showOffline(notice, status, hasData) {
  const absent = status === "absent";
  notice.replaceChildren(el("b", absent ? t("当前面板未连接实验会话", "No experiment session connected")
    : t("连接中断，正在重试", "Disconnected. Retrying…")));
  if (absent) {
    notice.append(el("p", t("启动带观察面板的本地会话，再打开终端给出的网址。", "Start a local lab with the observer and open the URL printed in the terminal.")),
      el("code", "labdojo start --session lab --panel-port 8767"),
      el("p", t("仅供本机非盲测使用。进入会话后，Agent 的指令和孔板变化会自动显示。",
        "For local, non-blind use. Agent actions and plate changes appear automatically.")));
  } else if (hasData) notice.append(el("span", t("显示上次同步的状态。", "Showing the last received state.")));
}

// Reuse the native instrument scene and the existing language and navigation controls.
export function openPipetting({ scene, loadCatalogue, asset, selectRoute }) {
  const root = byId("pipetting"), canvas = byId("scene"), model = byId("pipe-model");
  const slots = byId("pipe-stations"), notice = byId("pipe-notice"), content = byId("pipe-content");
  const layout = byId("pipe-layout"), layoutMax = byId("pipe-layout-max");
  const plan = byId("pipe-plan");
  const followBtn = byId("pipe-follow"), component = byId("pipe-component");
  const controller = new AbortController();
  const { signal } = controller;
  let live, frozen, selected = asset || instruments.keys().next().value, follow = !asset;
  let focus, pinnedPlates, metric = "volume", pairIndex = 0;
  const values = byId("pipe-values"), map = root.querySelector(".pipe-map");
  const views = byId("pipe-views"), large = byId("pipe-large"), zoom = byId("pipe-zoom");
  const scrub = byId("pipe-scrub"), play = byId("pipe-play"), prev = byId("pipe-prev"), next = byId("pipe-next");
  const record = byId("pipe-record");
  let view = "deck", historyBase, playback, previousStep, recordOpen = false;
  const tip = byId("pipe-tip");
  function showTip(event) {
    const dot = event.target.closest("[data-address]");
    if (!dot || (event.type === "focusin" && !dot.matches(":focus-visible"))) return;
    const bounds = dot.getBoundingClientRect();
    tip.textContent = dot.ariaLabel;
    tip.hidden = false;
    const x = Math.min(innerWidth - tip.offsetWidth - 8, bounds.left + bounds.width / 2 - tip.offsetWidth / 2);
    const y = bounds.top - tip.offsetHeight - 9;
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = (y < 8 ? bounds.bottom + 9 : y) + "px";
  }
  const hideTip = () => { tip.hidden = true; };
  for (const type of ["pointerover", "focusin"]) root.addEventListener(type, showTip, { signal });
  for (const type of ["pointerout", "focusout", "scroll"]) root.addEventListener(type, hideTip, { signal, capture: true });
  window.addEventListener("resize", hideTip, { signal });
  const stop = () => { clearInterval(playback); playback = null; };
  function resetHistory() {
    stop();
    historyBase = frozen = focus = pinnedPlates = null;
    recordOpen = false;
    pairIndex = 0;
  }
  let activeModel, mounted, latestDeck, timer, pending, version, status = "loading";
  root.hidden = false;
  content.hidden = notice.hidden = true;
  model.prepend(canvas);
  // Only refit an untouched 3D view when the canvas becomes visible.
  const framing = new ResizeObserver(() => {
    if (!model.hidden && canvas.clientWidth && canvas.clientHeight && scene?.model && scene.isDefaultView()) {
      scene.resetView();
    }
  });
  framing.observe(canvas);
  model.querySelector("button").onclick = () => scene?.resetView();
  function clearModel() {
    delete model.dataset.ready;
    mounted?.dispose();
    activeModel = mounted = latestDeck = null;
    delete model.dataset.failed;
  }
  async function showModel(deck) {
    const key = deck.station.asset;
    const identity = JSON.stringify([key, Object.keys(deck.station.slots), deck.profile]);
    const note = model.querySelector("span");
    const loading = t("正在载入 3D 模型…", "Loading 3D model…");
    const failed = t("模型未能载入，点击「3D 外观」重试。", "Model unavailable. Select 3D model to retry.");
    const request = activeModel?.identity === identity ? activeModel : { identity };
    try {
      if (request === activeModel) {
        latestDeck = deck;
        if (mounted) mounted.sync(deck.occupied);
        else note.textContent = model.dataset.failed ? failed : loading;
        return;
      }
      clearModel();
      activeModel = request;
      latestDeck = deck;
      note.textContent = loading;
      scene?.clear();
      if (Object.keys(deck.station.slots).some(k => !Object.hasOwn(deck.profile?.seats || {}, k))) {
        throw Error("Incomplete deck layout");
      }
      const item = (await loadCatalogue()).find(entry => entry.id === key);
      if (signal.aborted || request !== activeModel) return;
      const spec = item.view;
      const [loaded, three, labware] = await Promise.all([
        spec.assembly ? scene.showAssembly(spec) : scene.show(spec, { assetId: key }),
        import("three"), import("./sbs96_plate.js"),
      ]);
      if (signal.aborted || request !== activeModel) return;
      if (!loaded) throw Error("Model unavailable");
      const template = await labware.loadSbs96Plate(scene.loader).catch(() => null);
      if (signal.aborted || request !== activeModel) return;
      mounted = mountDeck(scene, deck.profile, three, labware, template);
      mounted.sync(latestDeck.occupied);
      model.dataset.ready = "true";
      note.textContent = "";
    } catch {
      if (signal.aborted || request !== activeModel) return;
      // Never reveal the unbound catalogue model with its demonstration plates.
      clearModel();
      scene?.clear();
      activeModel = request;
      model.dataset.failed = "true";
      note.textContent = failed;
    }
  }

  function selectStation(key) {
    recordOpen = false;
    selected = key;
    stop();
    focus = pinnedPlates = null;
    follow = false;
    if (!frozen) selectRoute(key);
    paint();
  }
  function renderRail(state) {
    byId("pipe-total").textContent = instruments.size;
    const detail = byId("pipe-instrument");
    detail.href = "/?view=instrument&id=" + selected;
    detail.textContent = t("仪器详情", "Details") + " ↗";
    slots.replaceChildren(...Array.from(instruments.keys(), key => {
      const station = state?.stations.find(s => s.asset === key);
      const count = station && Object.values(station.slots).filter(s => s.carrier).length;
      const item = button(null, () => selectStation(key));
      item.dataset.asset = key;
      item.setAttribute("aria-pressed", String(key === selected));
      item.append(el("span", stationName(key)));
      if (station) {
        const badge = el("small", count + "/" + Object.keys(station.slots).length);
        badge.title = t("已占板位 / 全部板位", "Occupied / total slots");
        item.append(badge);
      }
      return item;
    }));
  }

  // Freeze the whole window, so new arrivals or evictions cannot move the
  // scrubber under the user's hand. No simulation command is issued by playback.
  function inspect(event, index = defaultChoice(event), auto = false) {
    if (!auto) stop();
    historyBase ||= live;
    const { op } = choices(event)[index];
    if (frozen?.revision !== event.seq) frozen = frameAt(historyBase, event);
    follow = false;
    const device = frozen.stations.find(d => d.id === op.device);
    if (device) selected = device.asset;
    focus = pinnedPlates = null;
    pairIndex = index;
    paint();
  }
  function closeRecord() {
    recordOpen = false;
    paint();
    byId("pipe-events").querySelector('[aria-current="step"]')?.focus({ preventScroll: true });
  }
  function toggleRecord(event) {
    const sameStep = frozen?.revision === event.seq;
    if (recordOpen && sameStep) return closeRecord();
    recordOpen = true;
    inspect(event, sameStep ? pairIndex : defaultChoice(event));
    if (innerWidth <= 960) record.scrollIntoView({ block: "nearest" });
  }
  const recent = () => (historyBase || live).events;
  const at = () => recent().findIndex(e => e.seq === (frozen || live).revision);
  prev.onclick = () => inspect(recent()[at() + 1]);
  next.onclick = () => inspect(recent()[at() - 1]);
  scrub.oninput = () => inspect(recent()[recent().length - 1 - scrub.valueAsNumber]);
  play.onclick = () => {
    if (playback) { stop(); paint(); return; }
    const advance = () => {
      const i = at() - 1;
      if (i <= 0) stop();
      if (i >= 0) inspect(recent()[i], undefined, true);
    };
    playback = setInterval(advance, 1600);
    if (at() === 0) inspect(recent().at(-1), undefined, true);
    else advance();
  };
  followBtn.onclick = () => {
    follow = Boolean(frozen) || !follow;
    resetHistory();
    selectRoute(follow ? undefined : selected);
    paint();
  };
  function setView(key) {
    if (key === "model" && model.dataset.failed) clearModel();
    view = key;
    paint();
  }
  for (const item of views.children) item.onclick = () => setView(item.dataset.mode);
  plan.onclick = byId("pipe-layout-zoom").onclick = () => {
    if (layout.dataset.empty === "true") setView("compare");
    else setView(view === "layout" ? "deck" : "layout");
  };
  zoom.onclick = () => setView(large.hidden ? "spotlight" : "deck");
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape") return;
    if (recordOpen) closeRecord();
    else if (view === "spotlight" || view === "layout") setView("deck");
  }, { signal });

  function renderPlayer(state, frame) {
    const length = recent().length, position = length - at() - 1;
    scrub.max = Math.max(0, length - 1);
    scrub.value = position;
    scrub.disabled = play.disabled = length < 2;
    prev.disabled = position <= 0;
    next.disabled = !length || position === length - 1;
    play.textContent = playback ? t("暂停", "Pause") : t("播放", "Play");
    play.dataset.playing = Boolean(playback);
    byId("pipe-position").textContent = (length ? position + 1 : 0) + " / " + length;
    byId("pipe-position").title = t("当前步骤在保留记录中的位置", "Position in retained history");
    const step = byId("pipe-step");
    step.replaceChildren(el("time", t("仿真时间 ", "Sim time ") + clock(state.time_s)));
    if (!frame) { step.prepend(el("b", t("等待 Agent 操作…", "Waiting for agent actions…"))); return; }
    const choice = choices(frame)[frozen ? pairIndex : defaultChoice(frame)];
    const { op, pair } = choice, outcome = stepOutcome(frame, choice);
    const name = (actions()[op.action] || op.action) + (op.carrier ? " · " + op.carrier : "");
    const target = pair ? address(pair.source) + " → " + address(pair.target) : changedSites(op);
    const device = state.stations.find(s => s.id === op.device)?.asset;
    const context = device && device !== selected ? stationName(device) : "";
    const info = el("span", [context, name, target, outcome.value, outcome.note].filter(Boolean).join("  ·  "));
    if (!op.ok) info.className = "pipe-error";
    info.title = op.device || name;
    step.prepend(el("b", "#" + frame.seq), info);
  }

  function renderFollow() {
    const fresh = frozen && live.revision - historyBase.revision;
    followBtn.textContent = frozen ? t("返回实时", "Back to live") + (fresh ? " +" + fresh : "")
      : follow ? t("正在跟随 Agent", "Following agent") : t("跟随 Agent", "Follow agent");
    followBtn.setAttribute("aria-pressed", String(follow));
  }

  component.onchange = () => paint();
  values.onchange = () => paint();
  for (const mode of byId("pipe-modes").children) {
    mode.onclick = () => { metric = mode.dataset.metric; paint(); };
  }
  function paint() {
    if (signal.aborted) return;
    hideTip();
    const state = frozen || live;
    const frame = state?.events.find(e => e.seq === state.revision);
    if (follow && live) {
      const latest = live.events.map(operation).find(op => op?.device);
      selected = live.stations.find(s => s.id === latest?.device)?.asset || selected;
    }
    renderRail(state);
    const badge = byId("pipe-status");
    badge.dataset.state = status === "live" && frozen ? "history" : status;
    badge.textContent = ({
      loading: t("连接中", "Connecting"), absent: t("未连接", "Not connected"),
      stale: t("离线", "Offline"), live: frozen ? t("历史步骤", "History") : t("实时", "Live"),
    })[status];
    byId("pipe-title").textContent = stationName(selected);
    byId("pipe-session").textContent = live ? t("会话 ", "Session ") + live.session : t("移液实况", "Live pipetting");
    notice.hidden = status === "live" || status === "loading";
    if (!notice.hidden) showOffline(notice, status, Boolean(live));
    content.hidden = !state;
    if (!state) {
      clearModel();
      renderRecord(record, null);
      byId("pipe-events").replaceChildren(el("p", badge.textContent));
      byId("pipe-count").textContent = "";
      return;
    }
    const station = state.stations.find(s => s.asset === selected);
    const { occupied, seated, transfer, pairs, pair, arrival } = deckSelection(state, station, frame, frozen ? pairIndex : null);
    root.dataset.mode = view;
    const expanded = view === "compare" || view === "spotlight";
    const onDeck = view === "deck" && seated.length > 0;
    const planOpen = view === "layout" || (view === "deck" && !onDeck);
    for (const item of views.children) {
      item.setAttribute("aria-pressed", String(item.dataset.mode === (view === "spotlight" || planOpen ? "deck" : view)));
    }
    model.hidden = view !== "model";
    const deck = byId("pipe-deck");
    deck.hidden = !onDeck;
    layout.hidden = !onDeck && !planOpen;
    layoutMax.hidden = !planOpen;
    const layoutHost = planOpen ? layoutMax : byId("pipe-layout-home");
    if (layout.parentElement !== layoutHost) layoutHost.append(layout);
    const overview = byId("pipe-all");
    overview.hidden = view !== "all";
    if (overview.hidden) overview.replaceChildren();
    large.hidden = !expanded;
    const host = onDeck ? deck : expanded ? large : byId("pipe-small");
    if (map.parentElement !== host) host.append(map);
    const zoomLabel = t("返回工作台", "Back to deck");
    zoom.querySelector("span").textContent = expanded ? zoomLabel : "";
    zoom.title = zoom.ariaLabel = expanded ? zoomLabel : t("放大孔板", "Expand plate");
    renderPlayer(state, frame);
    renderFollow();
    const summary = byId("pipe-transfer");
    summary.hidden = !pairs.length;
    if (pairs.length) {
      const op = transfer.operations.find(o => o.pairs.includes(pair));
      const amount = pairs.reduce((sum, p) => sum + p.set_volume_ul, 0);
      const count = pairs.length > 1 ? pairs.length + t(" 对孔", " pairs") : "";
      const prefix = transfer === frame ? t("移液", "Transfer") : t("最近移液", "Last transfer");
      const duration = op?.duration_s != null && op.pairs.length === pairs.length ? clock(op.duration_s) : "";
      summary.textContent = [prefix + " #" + transfer.seq, count, t("指令量 ", "Requested ") + short(amount) + " µL",
        duration].filter(Boolean).join("  ·  ");
    }
    const trackArrival = arrival && (follow || frozen);
    const preferred = pair ? [pair.source[0], pair.target[0]] : trackArrival ? [arrival] : [];
    const all = Object.keys(state.plates).sort((a, b) => a.localeCompare(b, "en", { numeric: true }));
    const order = [...new Set([...(pinnedPlates || preferred), ...seated, ...all])].filter(id => all.includes(id));
    const deckIds = [...new Set([...preferred, ...seated])].filter(id => seated.includes(id));
    const ids = view === "deck" ? deckIds : view === "compare" || pinnedPlates || seated.length ? order.slice(0, 2) : [];
    const current = focus && ids.includes(focus[0]) ? focus : pair && ids.includes(pair.target[0])
      ? pair.target : (ids.length && [ids[0], Object.keys(state.plates[ids[0]].wells)[0] || "A1"]);
    const pick = (id, pos) => {
      stop();
      follow = false;
      recordOpen = false;
      focus = [id, pos];
      pinnedPlates = ids.slice(0, 2).includes(id) ? ids.slice(0, 2) : [id, ...ids].slice(0, 2);
      paint();
    };
    const choosePlate = (i, id) => {
      stop();
      follow = false;
      recordOpen = false;
      const swap = ids.indexOf(id);
      pinnedPlates = [...ids];
      if (swap >= 0) pinnedPlates[swap] = ids[i];
      pinnedPlates[i] = id;
      focus = [id, Object.keys(state.plates[id].wells)[0] || "A1"];
      paint();
    };
    const showPlate = (id, expand = false) => {
      if (!seated.includes(id)) return;
      view = expand ? "spotlight" : "deck";
      const target = [current, pair?.target, pair?.source].find(p => p?.[0] === id);
      pick(id, target?.[1] || Object.keys(state.plates[id].wells)[0] || "A1");
      if (!expand) {
        [...deck.querySelectorAll("article")].find(n => n.dataset.plateId === id)?.scrollIntoView({ block: "nearest" });
      }
    };
    const shown = view === "compare" || onDeck ? ids : current ? [current[0]] : [];
    zoom.hidden = onDeck;
    zoom.disabled = !expanded && !current;
    values.parentElement.hidden = metric === "composition" || !expanded;
    const related = view === "all" ? state.stations.flatMap(s =>
      Array.from(locatedPlates(s, state.plates).values(), entry => entry.id)) : planOpen ? seated : [];
    const display = renderMaps({ state, station, ids: shown, all, metric, pairs, pair,
      current, pick, choosePlate, numbers: expanded && values.checked, related,
      expandPlate: onDeck ? showPlate : null });
    if (view === "all") renderOverview(overview, { state, selected, display, name: stationName,
      choose(key) { view = "deck"; selectStation(key); } });
    const positions = { station, occupied, current, display, select: showPlate, profile: state.deck_layouts?.[station.asset] };
    if (!model.hidden) showModel(positions);
    else if (activeModel && (!mounted || latestDeck.station.asset !== station.asset)) {
      // Keep the camera on a loaded station, but cancel any pending or stale model.
      clearModel();
      scene?.clear();
    }
    if (!layout.hidden) renderPositions(layout, positions, planOpen);
    renderStation(byId("pipe-summary"), station);
    const step = state.run + "/" + state.revision + "/" + pairIndex;
    if (previousStep && step !== previousStep && transfer === frame && (pair || trackArrival)) {
      // The active pair is first even on stations with three or four plates.
      if (onDeck && (follow || frozen)) byId("pipe-plates").scrollTop = 0;
      root.querySelectorAll(".pipe-target").forEach(node => node.classList.add("pipe-arrival"));
    }
    previousStep = step;
    renderWell(state, current, display.names);
    renderEvents(historyBase || live, frozen, inspect, pairIndex, recordOpen, toggleRecord, closeRecord);
  }

  async function poll() {
    if (signal.aborted || document.hidden || pending) return;
    const request = pending = new AbortController();
    const deadline = setTimeout(() => request.abort(), 5000);
    try {
      const headers = { "X-LabDojo-Observer": "1" };
      if (version) headers["If-None-Match"] = version;
      const response = await fetch("/api/pipetting/state", {
        headers, cache: "no-store", signal: request.signal,
      });
      if (request.signal.aborted) return;
      if (response.status === 304) {
        if (status !== "live") { status = "live"; paint(); }
        return;
      }
      if (response.status === 404) {
        status = "absent";
        resetHistory();
        live = version = null;
      } else {
        if (!response.ok) throw Error("Snapshot unavailable");
        const next = await response.json();
        if (request.signal.aborted) return;
        if (live && next.run !== live.run) resetHistory();
        const holding = frozen && status === "live";
        version = response.headers.get("ETag");
        status = "live";
        live = next;
        if (holding) { renderFollow(); return; }
      }
      paint();
    } catch {
      if (!signal.aborted && !document.hidden) { status = "stale"; paint(); }
    } finally {
      clearTimeout(deadline);
      if (pending === request) pending = null;
      if (!signal.aborted && !document.hidden && status !== "absent") {
        timer = setTimeout(poll, status === "stale" ? 2000 : 600);
      }
    }
  }
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer);
    if (document.hidden) {
      pending?.abort();
      if (playback) { stop(); paint(); }
    }
    else poll();
  }, { signal });
  const stopLanguage = onLanguageChange(paint);
  paint();
  poll();
  return () => {
    controller.abort();
    framing.disconnect();
    stop();
    stopLanguage();
    clearTimeout(timer);
    pending?.abort();
    root.hidden = true;
    byId("pipe-small").append(map);
    byId("pipe-layout-home").append(layout);
    layout.hidden = true;
    clearModel();
    renderRecord(record, null);
    plan.replaceChildren();
    byId("pipe-pins").replaceChildren();
    document.querySelector("main.stage").prepend(canvas);
    for (const id of ["pipe-stations", "pipe-plates", "pipe-events", "pipe-detail", "pipe-loaded", "pipe-all", "pipe-legend", "pipe-step", "pipe-summary"]) {
      byId(id).replaceChildren();
    }
    for (const node of [...byId("pipe-modes").children, ...views.children, plan, byId("pipe-layout-zoom"), zoom, prev, play, next, followBtn, model.querySelector("button")]) node.onclick = null;
    scrub.oninput = component.onchange = values.onchange = null;
  };
}

function renderMaps({ state, station, ids, all, metric, pairs, pair, current, pick, choosePlate, numbers, related, expandPlate }) {
  const plates = byId("pipe-plates"), selector = byId("pipe-component"), legend = byId("pipe-legend");
  const wells = [...new Set([...ids, ...related])].flatMap(id => Object.values(state.plates[id].wells));
  const names = [...new Set(wells.flatMap(w => Object.keys(w.components)))].sort();
  const old = selector.value;
  selector.replaceChildren(...names.map(n => new Option(label(n), n)));
  if (names.includes(old)) selector.value = old;
  const key = selector.value;
  selector.hidden = metric !== "concentration" || !names.length;
  for (const mode of byId("pipe-modes").children) mode.setAttribute("aria-pressed", String(metric === mode.dataset.metric));
  const value = w => metric === "volume" ? volume(w) : w?.components[key]?.concentration || 0;
  const max = Math.max(0, ...wells.map(value));
  const unit = metric === "volume" ? "µL" : key ? concentrationUnit(wells.find(w => w.components[key]).components[key].unit) : "";
  const scale = byId("pipe-scale");
  scale.replaceChildren();
  if (metric === "composition") {
    names.forEach((name, i) => {
      const mark = el("i");
      mark.style.background = color(i);
      scale.append(mark, el("span", label(name)));
    });
    if (!names.length) scale.append(t("暂无已记录的组分", "No recorded components"));
  } else if (max > 0) scale.append("0", el("i", null, "pipe-gradient"), short(max) + " " + unit);
  else scale.append(t("无可显示的数值", "No values to display"));

  const sources = new Set(pairs.map(p => address(p.source)));
  const targets = new Set(pairs.map(p => address(p.target)));
  // Deck thumbnails and the full plate must agree on scale, units and mark colors.
  function well(id, pos) {
    const entry = state.plates[id].wells[pos], addr = address([id, pos]);
    const parts = Object.entries(entry?.components || {});
    const description = [addr, short(volume(entry)) + " µL", ...parts.map(([name, c]) =>
      label(name) + " " + short(c.concentration) + " " + concentrationUnit(c.unit))].join(" · ");
    // Equal sectors indicate presence. Concentrations with unlike units cannot be added.
    const colors = metric === "composition" ? parts.map(([name]) => color(names.indexOf(name)))
      : value(entry) > 0 ? ["hsl(219 60% " + (88 - 52 * value(entry) / max) + "%)"] : [];
    return { colors, addr, description, filled: volume(entry) > 0, source: sources.has(addr), target: targets.has(addr) };
  }
  function decorate(dot, id, pos) {
    const { colors, addr, description, filled, source, target } = well(id, pos);
    dot.dataset.well = pos;
    dot.dataset.address = addr;
    dot.ariaLabel = description;
    if (filled) dot.classList.add("pipe-filled");
    if (colors.length === 1) dot.style.background = colors[0];
    else if (colors.length) dot.style.background = "conic-gradient(" + colors.map((c, k) =>
      c + " " + (100*k/colors.length) + "% " + (100*(k+1)/colors.length) + "%"
    ).join(",") + ")";
    if (source) dot.classList.add("pipe-source");
    if (target) dot.classList.add("pipe-target");
  }
  const focusKey = document.activeElement?.dataset?.address;
  const panels = ids.map((id, i) => {
    const plate = state.plates[id], card = el("article"), title = el("header");
    card.dataset.plateId = id;
    if (expandPlate) {
      title.append(el("h3", id));
    } else {
      const select = el("select");
      select.setAttribute("aria-label", t("孔板 ", "Plate ") + (i + 1));
      select.append(...all.map(pid => new Option(pid, pid, false, id === pid)));
      select.onchange = () => choosePlate(i, select.value);
      title.append(select);
    }
    const location = plate.port || t("位置未知", "Unknown location");
    const key = location.startsWith(station.id + ".") && location.slice(station.id.length + 1);
    const port = el("span", key ? slotName(key, state.deck_layouts?.[station.asset]?.seats?.[key]) : location);
    port.title = location;
    const filled = Object.values(plate.wells).filter(w => volume(w) > 0).length;
    const stats = el("small", (expandPlate ? t("有液体 ", "Filled ") : "") + filled + " / " + (plate.rows * plate.columns));
    stats.title = t("有液体的孔 / 总孔数", "Filled wells / total wells");
    title.append(port, stats);
    if (expandPlate) {
      for (const role of ["source", "target"]) {
        if (pair?.[role][0] !== id) continue;
        const label = role === "source" ? t("吸液", "From") : t("分液", "To");
        title.append(el("b", label + " " + pair[role][1], "pipe-role-" + role));
      }
      const expand = button(t("放大孔板", "Expand plate"), () => expandPlate(id, true), "pipe-expand gh");
      expand.ariaLabel = expand.textContent + " " + id;
      expand.prepend(byId("pipe-zoom").querySelector("svg").cloneNode(true));
      title.append(expand);
    }
    if (plate.sealed) title.append(el("small", t("已封板", "Sealed")));
    const grid = el("div", null, "pipe-grid");
    grid.classList.toggle("pipe-numbers", numbers && metric !== "composition");
    grid.dataset.plate = id;
    grid.style.setProperty("--cols", plate.columns);
    grid.style.setProperty("--rows", plate.rows);
    grid.append(el("span"));
    for (let col = 1; col <= plate.columns; col++) grid.append(el("span", col));
    for (let y = 0; y < plate.rows; y++) {
      const row = String.fromCharCode(65 + y);
      grid.append(el("span", row));
      for (let col = 1; col <= plate.columns; col++) {
        const pos = row + col, entry = plate.wells[pos], addr = address([id, pos]);
        const dot = button(null, () => pick(id, pos));
        decorate(dot, id, pos);
        dot.setAttribute("aria-pressed", String(Boolean(current && address(current) === addr)));
        if (numbers && metric !== "composition" && volume(entry)) {
          const n = value(entry);
          dot.textContent = String(Number(n.toPrecision(n >= 1 ? 3 : 2))).replace(/^0\./, ".");
          dot.style.color = max && n / max > .62 ? "#fff" : "#112442";
        }
        grid.append(dot);
      }
    }
    card.append(title, grid);
    return card;
  });
  plates.replaceChildren(...panels);
  plates.dataset.count = panels.length;
  if (!panels.length) plates.append(el("p", all.length
    ? t("台面上没有孔板。可在孔板对照中查看其他位置。", "No plates on deck. Use Compare plates to inspect other locations.")
    : t("本次会话没有孔板。", "No plates in this session.")));
  if (focusKey) [...plates.querySelectorAll("button")].find(node => node.dataset.address === focusKey)?.focus({ preventScroll: true });
  legend.replaceChildren(el("span", t("空孔", "Empty"), "empty"), el("span", t("有液体", "Liquid"), "liquid"));
  if (pairs.length) {
    legend.append(el("span", t("吸液孔", "Source"), "source"), el("span", t("分液孔", "Target"), "target"));
  }
  if (metric === "composition") legend.append(el("small", t("扇区仅表示组分存在", "Sectors show presence only")));
  return { names, well };
}

function renderWell(state, current, palette) {
  const detail = byId("pipe-detail");
  const title = byId("pipe-well-title"), status = byId("pipe-well-status");
  title.textContent = current ? address(current) : t("选择孔位", "Select a well");
  detail.replaceChildren();
  status.textContent = "";
  if (!current) return;
  const [id, pos] = current;
  const plate = state.plates[id], well = plate.wells[pos];
  const last = state.events.find(e => e.seq <= state.revision && Object.hasOwn(e.changes[id] || {}, pos));
  const before = last?.changes[id][pos];
  status.textContent = last ? t("最近变化 ", "Last change ") + "#" + last.seq + " · " + clock(last.time_s)
    : t("当前状态", "Current state");
  const number = el("div", null, "pipe-reading");
  number.append(el("strong", short(volume(well))), el("span", "µL"));
  if (last) {
    const delta = volume(well) - volume(before);
    const sign = delta > 0 ? "+" : "";
    number.append(el("small", sign + short(delta) + " µL", delta < 0 ? "pipe-negative" : delta > 0 ? "pipe-positive" : ""),
      el("small", t("原 ", "Was ") + short(volume(before)) + " µL", "pipe-before"));
  }
  number.append(el("small", t("孔容量 ", "Capacity ") + short(plate.capacity_ul) + " µL", "pipe-capacity"));
  const level = el("div", null, "pipe-level");
  level.setAttribute("aria-hidden", "true");
  const fraction = w => Math.min(1, Math.max(0, volume(w) / plate.capacity_ul)) * 100 + "%";
  level.style.setProperty("--fill-height", fraction(well));
  if (last) {
    level.style.setProperty("--old-height", fraction(before));
    level.classList.add("has-before");
  }
  const summary = el("div", null, "pipe-sample");
  summary.append(level, number);
  detail.append(summary);
  const names = [...new Set([...Object.keys(well?.components || {}), ...Object.keys(before?.components || {})])];
  if (names.length) {
    const table = el("table"), header = el("tr");
    header.append(el("th", t("组分", "Component")), el("th", t("含量", "Amount")), el("th", t("平均浓度", "Mean conc.")));
    table.append(header);
    for (const name of names) {
      const curr = well?.components[name], old = before?.components[name];
      const unit = (curr || old).unit;
      const diff = (a, b, suffix) => {
        const format = n => n == null ? t("空孔", "Empty") : short(n) + " " + suffix;
        const cell = el("td", format(b));
        if (last && a !== b) cell.append(el("small", a == null ? t("原为空孔", "Previously empty") : t("原 ", "Was ") + format(a)));
        return cell;
      };
      const row = el("tr");
      const component = el("td", label(name));
      if (palette.includes(name)) component.style.setProperty("--component", color(palette.indexOf(name)));
      component.title = name;
      row.append(component, diff(old?.amount ?? 0, curr?.amount ?? 0, unit),
        diff(volume(before) ? old?.concentration ?? 0 : null, volume(well) ? curr?.concentration ?? 0 : null, concentrationUnit(unit)));
      table.append(row);
    }
    detail.append(table);
  } else detail.append(el("p", volume(well) ? t("有液体，未记录溶质。", "Liquid present, no recorded solute.")
    : t("空孔", "Empty well")));
}

function renderEvents(live, frozen, inspect, index, open, toggle, close) {
  const list = byId("pipe-events"), active = frozen || live;
  const station = key => stationName(live.stations.find(s => s.id === key)?.asset);
  // Walk the window once in reverse. Thumbnails only need custody and slots,
  // so do not clone the contents of every well for every row.
  const deck = { stations: live.stations, deck_layouts: { ...live.deck_layouts },
    plates: Object.fromEntries(Object.entries(live.plates).map(([id, p]) => [id, { port: p.port }])) };
  const record = byId("pipe-record");
  if (!open) renderRecord(record, null);
  const focused = list.contains(document.activeElement) && document.activeElement.matches(":focus-visible");
  const rows = live.events;
  byId("pipe-count").textContent = t("最近 ", "Last ") + live.events.length + t(" 条", "");
  const names = actions();
  const keepScroll = frozen && list.scrollTop;
  list.replaceChildren();
  if (!rows.length) list.append(el("p", t("等待 Agent 操作…", "Waiting for agent actions…")));
  for (const row of rows) {
    const chosen = row.seq === active.revision;
    const options = choices(row);
    const position = chosen && frozen ? index : defaultChoice(row);
    const { op, pair } = options[position];
    const outcome = stepOutcome(row, options[position]);
    const name = names[op.action] || op.action;
    const location = pair ? address(pair.source) + " → " + address(pair.target) : name + (op.carrier ? " · " + op.carrier : "");
    const device = deck.stations.find(s => s.id === op.device);
    const plan = device && resolvePlan(device, deck.deck_layouts[device.asset]);
    const thumbnail = drawThumbnail(plan, plan && locatedPlates(device, deck.plates), op);
    rewindDeck(deck, row);
    const item = button(null, () => toggle(row), "pipe-event");
    item.dataset.seq = row.seq;
    item.setAttribute("aria-controls", record.id);
    item.setAttribute("aria-expanded", String(chosen && open));
    if (chosen) {
      item.setAttribute("aria-current", "step");
      if (open) renderRecord(record, row, options[position], location, close);
    }
    if (!op.ok) item.classList.add("pipe-failed");
    const heading = el("span", null, "pipe-event-head");
    heading.append(el("span", "#" + row.seq, "pipe-seq"), el("b", location), el("time", clock(row.time_s)));
    const details = el("span", null, "pipe-event-lines");
    const subtitle = [station(op.device), pair && name].filter(Boolean).join(" · ");
    if (subtitle) details.append(el("small", subtitle));
    const preview = (label, value, cls) => {
      const line = el("span", null, cls);
      line.append(el("small", label), el("span", value));
      return line;
    };
    if (op.exchange) {
      const cli = preview("CLI", commandPreview(op), "pipe-cli");
      cli.title = op.exchange.cli + (op.exchange.partial ? " …" : "");
      details.append(cli);
    }
    details.append(preview(op.exchange ? "Return" : t("结果", "Result"), returnPreview(op, outcome), "pipe-outcome"));
    item.append(heading, thumbnail, details);
    list.append(item);
    if (chosen && options.length > 1) {
      const select = el("select");
      select.className = "pipe-pairs";
      select.setAttribute("aria-label", t("选择批次孔对", "Select pair in batch"));
      options.forEach(({ op: step, pair: p }, i) => {
        const label = p ? address(p.source) + " → " + address(p.target) + "   " + short(p.set_volume_ul) + " µL"
          : [station(step.device), names[step.action] || step.action, changedSites(step), step.error].filter(Boolean).join(" · ");
        select.add(new Option((i + 1) + " / " + options.length + "   " + label, String(i), false, i === position));
      });
      select.onchange = () => inspect(row, Number(select.value));
      list.append(select);
    }
  }
  list.scrollTop = keepScroll || 0;
  if (frozen) {
    const active = list.querySelector('[aria-current="step"]');
    const end = list.querySelector("select") || active;
    if (focused) active.focus({ preventScroll: true });
    const offset = active.offsetTop - list.scrollTop;
    if (offset < 0) list.scrollTop = active.offsetTop;
    else if (end.offsetTop + end.offsetHeight > list.scrollTop + list.clientHeight) {
      list.scrollTop = end.offsetTop + end.offsetHeight - list.clientHeight;
    }
  }
}
