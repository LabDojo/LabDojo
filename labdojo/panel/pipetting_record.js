// Inspector for one observed operation. Neither selection nor copying invokes the CLI.
import { isEnglish, t } from "./i18n.js";
import { commandBox, copyTextButton } from "./replay-commands.js";
import { el } from "./pipetting_deck.js";

const seconds = n => Number(n.toFixed(3)) + " s";
const arrow = values => values.join(" → ");

export function commandPreview(op) {
  const cmd = op.exchange?.cli;
  if (!cmd) return "";
  // The station name already sits above the summary. Keep the action and
  // destination legible even on the narrowest desktop sidebar.
  let short = cmd.replace(/^labdojo (?:--session \S+ )?/, "");
  if (op.device && short.startsWith("call " + op.device + " ")) short = "call … " + op.action;
  if (op.device && short.startsWith("transfer ")) short = short.replace("--to " + op.device + ".", "--to …");
  return short + (op.exchange.partial ? " …" : "");
}

export function returnPreview(op, outcome) {
  const r = op.exchange?.reply.result;
  const sites = Object.values(op.changed || {}).map(arrow).join(", ");
  const detail = outcome.note || sites || (r?.duration_s != null ? seconds(r.duration_s) : r?.status);
  return [outcome.value, detail].filter(Boolean).join(" · ");
}

function resultFields(op, pair) {
  const reply = op.exchange.reply;
  const r = reply.result || {};
  const fields = el("dl");
  const add = (name, value) => {
    if (value == null || value === "") return;
    fields.append(el("dt", name), el("dd", value));
  };
  if (op.error) add(t("错误", "Error"), op.error);
  add(t("参数", "Parameter"), reply.error?.parameter);
  add(t("状态", "Status"), r.status || r.deck?.state || r.result?.state);
  if (r.result?.shield_open != null) add(t("护罩", "Shield"), r.result.shield_open ? t("已打开", "Open") : t("已关闭", "Closed"));
  add(t("孔板", "Plate"), r.carrier);
  add(t("来源", "From"), pair ? pair.source.join(" · ") : r.from || r.from_port);
  add(t("目标", "To"), pair ? pair.target.join(" · ") : r.to || r.to_port);
  if (pair) add(t("设定体积", "Set volume"), pair.set_volume_ul + " µL");
  if (r.transfer_count) add(t("整批孔对", "Pairs in batch"), r.transfer_count);
  for (const [key, site] of Object.entries(r.placements || {})) add(key, r.changed?.[key] ? arrow(r.changed[key]) : site);
  for (const [key, slot] of Object.entries(r.deck?.slots || {})) {
    const plate = slot.confirmed ? slot.carrier || t("空", "Empty") : t("未确认", "Unconfirmed");
    add(key, [slot.site, plate].filter(Boolean).join(" · "));
  }
  for (const [key, value] of Object.entries(r.summary || {})) add(key, value);
  add(t("转运次数", "Moves"), r.moves);
  if (r.duration_s != null) add(t("耗时", "Duration"), seconds(r.duration_s));
  if (reply.time_s != null) add(t("仿真时间", "Sim time"), seconds(reply.time_s));
  return fields;
}

export function renderRecord(panel, row, choice, name, close) {
  if (!row) {
    panel.hidden = true;
    panel.replaceChildren();
    delete panel.dataset.step;
    return;
  }
  const { op, pair } = choice;
  const key = [row.seq, row.operations.indexOf(op), op.pairs.indexOf(pair), isEnglish()].join("/");
  if (panel.dataset.step === key) return;
  panel.dataset.step = key;
  const header = el("header");
  const title = el("h3", "#" + row.seq + " · " + name);
  title.id = "pipe-record-title";
  const back = el("button", t("收起", "Close"), "gh");
  back.type = "button";
  back.onclick = close;
  header.append(title, back);
  panel.replaceChildren(header);
  panel.hidden = false;
  panel.parentElement.scrollTop = 0;
  if (op.batch_index != null) {
    const status = row.ok ? "" : t(" · 批次中断", " · Batch stopped");
    panel.append(el("small", t("批次第 " + op.batch_index + " 项", "Batch item " + op.batch_index) + status));
  }
  const data = op.exchange;
  if (!data) {
    // Old observers know the effect but cannot recover the submitted command.
    panel.append(el("p", t("此步骤仅保留操作摘要，未记录 CLI 命令和返回值。",
      "Only the action summary was recorded for this step. CLI and response are unavailable.")));
    return;
  }
  if (data.partial) {
    const compact = el("div", null, "rs-cmd-box");
    compact.append(el("div", t("CLI 命令 · 摘要", "CLI command · Summary"), "rs-cmd-head"),
      el("div", "$ " + data.cli + " …", "rs-cmd-pre"));
    panel.append(compact);
  } else {
    const command = commandBox([data.cli], t("CLI 命令", "CLI command"), !isEnglish());
    const code = command.querySelector("code");
    // Keep the two hyphens with their flag name without changing copied text.
    code.replaceChildren(...code.textContent.split(/(\s+)/).map(word =>
      word.startsWith("--") ? el("span", word, "pipe-flag") : word));
    panel.append(command);
  }
  const head = el("header", null, "pipe-return-title");
  const status = el("span", op.ok ? "OK" : "ERROR", op.ok ? "pipe-positive" : "pipe-error");
  head.append(el("b", t("返回值 · Return", "Return")), status);
  const result = el("div", null, "pipe-return");
  result.append(head, resultFields(op, pair));
  const exportView = el("details");
  const json = JSON.stringify(data.reply, null, 2);
  const copy = copyTextButton(json, !isEnglish());
  copy.setAttribute("aria-label", t("复制返回 JSON", "Copy response JSON"));
  exportView.append(el("summary", t("查看公开 JSON", "View public JSON")), copy, el("pre", json));
  result.append(exportView);
  panel.append(result);
}
