import { initReplayStage } from "./replay-stage.js";

const run = new URLSearchParams(location.search).get("run");
const tab = run?.startsWith("serial_dilution_") ? "serial_dilution"
  : run === "l5_sirna_lnp_recorded" ? "scale_pool" : run;
if (!location.hash && tab) history.replaceState(null, "", "#replay=tab=" + encodeURIComponent(tab));

const language = window.frameElement?.ownerDocument.documentElement.lang === "en" ? "en" : "zh";
function updateHeader(lang) {
  document.documentElement.lang = lang;
  document.title = window.frameElement?.title || "LabDojo";
  document.getElementById("replay-stage-heading").textContent = document.title;
}
updateHeader(language);
const player = initReplayStage(language);
window.setReplayLanguage = lang => {
  updateHeader(lang);
  player.setLang(lang);
};
