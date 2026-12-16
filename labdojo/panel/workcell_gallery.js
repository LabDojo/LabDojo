// The same twelve layouts as the site catalogue. Keep the catalogue key separate
// from the mechanics file, in particular the four-metre DNA line vs. a bare rail.
import { english, setLabel, setText } from "./i18n.js";
import { Vector3 } from "three";

export const WORKCELLS = {
  l5_biofoundry_hall: { label: "Foundry One", note: "6 座实验岛 · 73 台仪器", kind: "hall" },
  maglev_line: { label: "磁悬浮环线", note: "闭环轨道与多工位转运", direction: [.68, 1.18, 1.52], kind: "loop" },
  rail_arm: { label: "DNA 导轨产线", note: "直线导轨 · 12 工位与九板小车", direction: [.62, 1.18, 1.58],
    assembly: "dna_rail_automation", kind: "loop" },
  planar_motor_platform: { label: "平面磁浮台", note: "二维平台与独立动子", direction: [.52, 1.34, 1.18] },
  plate_analysis_cell: { label: "微孔板处理与分析", note: "磁悬浮双道 · 4 台 PF400", direction: [0, 1.15, 1] },
  screening_cell: { label: "高通量筛选", note: "PF400 · 六板导轨筛选站", direction: [.423, .554, .906] },
  chromatography_cell: { label: "色谱分析", note: "双机械臂 · 液相与气相色谱", direction: [.515, .325, .857] },
  materials_cell: { label: "固体材料表征", note: "xArm 6 · 热分析与 XRD", direction: [.326, .70, .946] },
  plate_cell: { label: "微孔板处理", note: "PF400 · 分液、洗板与振荡", direction: [.602, .625, .799] },
  water_cell: { label: "水质分析", note: "xArm 6 · 样品瓶架与试管架", direction: [.326, .70, .946] },
  optics_cell: { label: "光学表征", note: "PF400 · 双机光学读数", direction: [.454, .577, .891] },
  dispensing_cell: { label: "液体处理", note: "PF400 · 六板导轨移液与成像", direction: [-.309, .625, .951] },
};

const byId = id => document.getElementById(id);
// The two runnable workcells have their own live controllers, not a static preview.
const entries = [
  ...Object.entries(WORKCELLS),
  ["pipeline", { label: "三设备流水线", note: "Flex 配液 · 机械臂 · 读板" }],
  ["protein-pipeline", { label: "蛋白流水线", note: "三台表征仪器串联" }],
];
export const isWorkcell = route => route?.view === "demo" && Object.hasOwn(WORKCELLS, route.id);

export function installWorkcellList() {
  const group = byId("workcell-list");
  byId("workcell-count").textContent = entries.length;
  for (const [id, item] of entries) {
    const link = document.createElement("a");
    link.className = "row-link";
    link.dataset.route = "";
    link.dataset.demo = id;
    link.href = "/?view=demo&id=" + id;
    const text = document.createElement("span");
    text.className = "txt";
    const title = document.createElement("b"), sub = document.createElement("small");
    setText(title, item.label);
    setText(sub, item.note);
    text.append(title, sub);
    setLabel(link, "title", item.note);
    link.append(text);
    group.append(link);
  }
}

let active = null;
export function leaveWorkcell() {
  active?.destroy();
  active = null;
  byId("workcell-tools").hidden = true;
  byId("workcell-actions").replaceChildren();
}

export function workcellReady() {
  return active?.ready === true;
}

export async function showWorkcellPreview(id, scene, { notice, retry, updateInsets }) {
  const item = WORKCELLS[id];
  const canvas = byId("scene");
  const toolbar = byId("workcell-tools");
  const status = byId("workcell-status");
  const actions = byId("workcell-actions");
  let hallFrame = null;
  const state = active = {
    ready: false,
    destroy() {
      hallFrame?.remove();
      hallFrame = null;
      delete toolbar.dataset.loaded;
      delete canvas.dataset.model;
    },
  };
  toolbar.hidden = false;
  setText(byId("workcell-title"), item.label);
  setLabel(canvas, "aria-label", item.label + " 3D 布局", english(item.label) + " 3D layout");
  const caption = item.kind === "hall" ? "编排原型 · 固定脚本"
    : item.kind === "loop" ? "机械转运 · 固定脚本" : "3D 布局预览";
  setText(status, item.note + " · " + caption, english(item.note) + " · " + english(caption));
  notice("正在加载 " + item.label + "…", "Loading " + english(item.label) + "…");
  updateInsets();

  const button = (label, fn, primary = false) => {
    const node = document.createElement("button");
    node.type = "button";
    setText(node, label);
    node.className = primary ? "btn primary" : "btn";
    node.addEventListener("click", fn);
    actions.append(node);
    return node;
  };
  function ready() {
    state.ready = true;
    toolbar.dataset.loaded = id;
    canvas.dataset.model = id;
    notice("");
    updateInsets();
  }
  function failed() {
    if (active !== state) return;
    state.destroy();
    actions.replaceChildren();
    notice("无法加载" + item.label + "的 3D 布局。", "Could not load the 3D layout for " + english(item.label) + ".");
    button("重新加载", retry, true);
    updateInsets();
  }

  if (item.kind === "hall") {
    // Isolate the hall renderer and its controls. Removing the frame also
    // cancels an in-flight load when the user switches layouts.
    hallFrame = document.createElement("iframe");
    hallFrame.className = "hall-frame";
    setLabel(hallFrame, "title", "Foundry One 三维大厅");
    hallFrame.style.visibility = "hidden";
    hallFrame.addEventListener("hall-ready", ({ detail }) => {
      if (active !== state || !hallFrame) return;
      hallFrame.style.visibility = "visible";
      button("双臂小车", () => detail("rail_closeup"));
      button("磁浮接驳", () => detail("maglev_docks"));
      button("复位视角", () => detail("overview"));
      ready();
    }, { once: true });
    hallFrame.addEventListener("hall-failed", failed, { once: true });
    hallFrame.addEventListener("load", () => {
      if (hallFrame && !hallFrame.contentDocument?.getElementById("stage")) failed();
    }, { once: true });
    hallFrame.src = "l5_preview.html?embedded=1";
    canvas.after(hallFrame);
    return;
  }

  const assembly = item.assembly || id;
  const view = { assembly: `models/workcells/${assembly}/${assembly}.toml`,
    playback: item.kind || "stages", fit_direction: item.direction };
  let play;
  try {
    if (!scene) throw new Error("WebGL unavailable");
    const result = await scene.showAssembly(view, {
      fitMargin: .94,
      onClipFrame: item.kind === "loop" ? (seconds, running, duration) => {
        if (active !== state || !play) return;
        const text = running ? "暂停" : seconds >= duration ? "重新播放" : seconds > 0 ? "继续播放" : "播放转运";
        setText(play, text);
      } : null,
    });
    if (active !== state || !result) return;
    if (result.missing.length) throw new Error("Incomplete assembly");
    scene.grid.visible = false;
    if (item.kind === "loop") {
      play = button("播放转运", () => scene.continuous ? scene.pauseClip() : scene.playClip(), true);
    } else if (scene.inspection?.length) {
      const toggle = button("切换工位", () => {
        const next = toggle.getAttribute("aria-pressed") !== "true";
        scene.setInspection(next);
        toggle.setAttribute("aria-pressed", String(next));
        setText(toggle, next ? "还原工位" : "切换工位");
      });
      toggle.setAttribute("aria-pressed", "false");
    }
    button("俯视", () => {
      scene.controls.target.copy(scene.center);
      scene.fit(scene.bounds, scene.center, new Vector3(0, 1, .001), .93);
      scene.controls.update();
      scene.drawSoon();
    });
    button("复位视角", () => scene.resetView());
    ready();
    scene.drawSoon();
  } catch (error) {
    if (active !== state) return;
    console.warn("工作站预览加载失败", id, error);
    scene?.clear();
    failed();
  }
}
