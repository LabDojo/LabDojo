// Local panel UI only. Never rewrite a simulation payload, prompt or saved run.
import { labels } from "./panel_labels.js";

const key = "labdojo.panel.language";
const listeners = new Set();
const bindings = new WeakMap();
const stored = () => {
  try { return localStorage.getItem(key); } catch { return null; }
};
let language = stored() === "en" ? "en" : "zh";
export const isEnglish = () => language === "en";
export const t = (zh, en) => isEnglish() ? en : zh;
export function onLanguageChange(callback) {
  listeners.add(callback);
  return () => listeners.delete(callback);
}

// Translate complete labels before separating compound labels. Opaque IDs,
// command names and unrecognized data pass through unchanged.
export function english(value) {
  if (typeof value !== "string" || !/[\u3400-\u9fff]/.test(value)) return value;
  if (Object.hasOwn(labels, value)) return labels[value];
  // Numeric labels and public status strings supplied by the panel service.
  const formatted = value
    .replace(/^([\d. /]+) 孔$/, "$1 wells")
    .replace(/^(\d+) 档$/, "$1 levels")
    .replace(/^(\d+)[ ]?支$/, "$1")
    .replace(/^([A-Z]?\d+) 至 ([A-Z]?\d+)（(\d+) 个）$/, "$1 to $2 ($3)")
    .replace(/^(m\/z )?([+\-.,\d]+) 至 ([+\-.,\d]+)(.*)$/, "$1$2 to $3$4")
    .replace(/^样品 ([A-Z]\d+)$/, "Sample $1")
    .replace(/^参比 ([A-Z]\d+)$/, "Reference $1")
    .replace(/^毛细管 (\S+) 表观转变$/, "Capillary $1 apparent transition")
    .replace(/^毛细管 (\S+)$/, "Capillary $1")
    .replace(/^(\d+) 台仪器$/, "$1 instruments")
    .replace(/^(?:模型)?缺少 (\d+) 个绑定部件$/, "Missing model bindings ($1)")
    .replace(/^GLB 中找不到：(.+)$/, "Missing from GLB ($1)")
    .replace(/^统一世界参数「(.*)」不合法，已回退至默认演示。$/, "Invalid world ($1). Showing the default demo.")
    .replace(/^未识别的页面参数「(.*)」，已切换至默认演示。$/, "Unknown page ($1). Showing the default demo.")
    .replace(/^未找到演示「(.*)」，已回退至默认演示。$/, "Demo not found ($1). Showing the default demo.")
    .replace(/^未找到仪器「(.*)」，已切换至默认仪器。$/, "Instrument not found ($1). Showing the default instrument.")
    .replace(/^找不到预览部件：(.+)$/, "Missing preview part ($1)")
    .replace(/^本地仿真服务返回 (\d+)$/, "Local simulator returned HTTP $1")
    .replace(/^无法启动 3D：(.*)$/, "Could not start 3D. $1")
    .replace(/^12 工位长轨加载失败：(.*)$/, "Could not load the 12-station rail. $1")
    .replace(/^第 (\d+) 步$/, "Step $1")
    .replace(/^已确认载具 (\d+)$/, "Confirmed carriers ($1)")
    .replace(/^未映射槽位 (\d+) 个（未显示载具）$/, "$1 unmapped slots (carriers hidden)")
    .replace(/^(\d+) 个（均空闲，无假显示）$/, "$1 (all empty)")
    .replace(/^(\d+) 个$/, "$1")
    .replace(/^合成(空瓶| 10 mL 空管)只读托管（(\d+) 个未映射逻辑槽）$/, (_, kind, n) =>
      "Read-only simulated " + (kind === "空瓶" ? "vials" : "10 mL vessels") + " (" + n + " unmapped slots)")
    .replace(/^托管空(瓶|管) (\d+) \/ (\d+)（(.+)）$/, (_, kind, used, total, slots) =>
      (kind === "瓶" ? "Empty vials" : "Empty vessels") + " " + used + " / " + total + " (" + (slots === "全空" ? "all slots empty" : slots) + ")")
    .replace(/^状态 ([^·]+)$/, "State $1")
    .replace(/^统一世界公开快照读取失败（HTTP (\d+)），已清理舞台。$/, "Public snapshot failed (HTTP $1). Stage cleared.")
    .replace(/^([^·]+)已(打开|关闭)$/, (_, part, action) =>
      (Object.hasOwn(labels, part) ? labels[part] : part) + (action === "打开" ? " open" : " closed"));
  if (formatted !== value) return formatted;
  for (const separator of [" · ", " → ", " / "]) {
    if (value.includes(separator)) return value.split(separator).map(english).join(separator);
  }
  return value;
}
export const localize = value => isEnglish() ? english(value) : value;

// Keep bindings on individual text and attribute nodes. Removed rows can be
// collected, and a language change never rebuilds controls or a WebGL scene.
function bind(node, zh, en) {
  if (zh === en) bindings.delete(node);
  else bindings.set(node, { zh, en });
  const value = t(zh, en);
  if (node.nodeValue !== value) node.nodeValue = value;
}

export function textNode(value, en = english(value)) {
  const node = document.createTextNode("");
  bind(node, String(value), String(en));
  return node;
}

export function setText(element, value, en = english(value)) {
  const zh = String(value ?? "");
  if (element.childNodes.length === 1 && element.firstChild.nodeType === Node.TEXT_NODE) {
    const node = element.firstChild;
    const pair = bindings.get(node);
    if (pair && pair.zh === zh && pair.en === en && node.nodeValue === t(zh, en)) return;
    bind(node, zh, String(en ?? ""));
  } else if (zh || en) {
    element.replaceChildren(textNode(zh, en));
  } else {
    element.replaceChildren();
  }
}

export function setLabel(element, name, value, en = english(value)) {
  if (!element.hasAttribute(name)) element.setAttribute(name, "");
  bind(element.getAttributeNode(name), value, en);
}

function visitLabels(visit) {
  const root = document.documentElement;
  const nodes = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (nodes.nextNode()) visit(nodes.currentNode);
  for (const node of root.querySelectorAll("[title], [aria-label], [placeholder], [alt]")) {
    for (const name of ["title", "aria-label", "placeholder", "alt"]) {
      const attr = node.getAttributeNode(name);
      if (attr) visit(attr);
    }
  }
}

function updateSwitch() {
  document.documentElement.lang = t("zh-CN", "en");
  for (const button of document.querySelectorAll("[data-language]")) {
    button.setAttribute("aria-pressed", String(button.dataset.language === language));
  }
}

function selectLanguage(next) {
  if (next === language || !["zh", "en"].includes(next)) return;
  language = next;
  updateSwitch();
  visitLabels(node => {
    const pair = bindings.get(node);
    if (pair) node.nodeValue = t(pair.zh, pair.en);
  });
  for (const callback of listeners) callback(language);
}

// Run once, before the entry module fills in live data and archive text.
if (typeof document !== "undefined") {
  visitLabels(node => {
    const source = node.nodeValue;
    const label = source.trim();
    if (Object.hasOwn(labels, label)) bind(node, source, source.replace(label, () => labels[label]));
  });
  updateSwitch();
  for (const button of document.querySelectorAll("[data-language]")) {
    button.addEventListener("click", () => {
      const next = button.dataset.language;
      try { localStorage.setItem(key, next); } catch { /* Session-only if storage is blocked. */ }
      selectLanguage(next);
    });
  }
  // Other open panel pages and pages restored via browser Back share the choice.
  window.addEventListener("storage", e => {
    if (e.key === key) selectLanguage(e.newValue);
  });
  window.addEventListener("pageshow", e => {
    if (e.persisted) selectLanguage(stored());
  });
}
