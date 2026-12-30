// The Lab groups runnable workflows and recordings under the hardware they use.
// The standalone replay index and the Lab use the same player.
// Master and detail: the left card always lists the current area and keeps the selected row tinted; a
// second card on the right shows the selected item (/?view=demo&id=..., /?view=instrument&id=...). One
// click (or an arrow key in the list) selects another item. Selecting is atomic: a new generation number
// invalidates every request, timer and model load of the previous item, the 3D scene drops its model and
// bindings, and the detail card, capsules and stage chips are reset before the new item renders.

import { english, isEnglish, localize, onLanguageChange, setLabel, setText, textNode } from "./i18n.js";
import { instrumentNotes } from "./instrument_notes.js";
import { openPipetting, isPipette } from "./pipetting.js";
import { Box3, Vector3 } from "three";
import { ARM_PLAYBACK_MS, Scene, stageUrl } from "./scene.js";
import { loadOverviewLayout } from "./instrument_overview.js";
import {
  WORKCELLS, installWorkcellList, isWorkcell, leaveWorkcell, showWorkcellPreview, workcellReady,
} from "./workcell_gallery.js";
import { buildKs4000Inspection, ks4000InspectionPhase } from "./ks4000_inspection.js";
import {
  classifyLivePayload,
  createLiveWorldController,
  validateWorldKey,
} from "./world_panel_controller.js";
import {
  attachFineOpsReplay,
  extractFineOpsTrajectory,
} from "./pf400_fine_replay.js";

const byId = (id) => document.getElementById(id);
const DNA_RAIL_AUTOMATION_ID = "dna-rail-automation";
const DNA_RAIL_AUTOMATION_VIEW = { assembly: "models/workcells/dna_rail_automation/dna_rail_automation.toml", playback: "loop", fit_direction: [-.19, 1.72, 1.42] };
const DEMOS = {
  reader: { label: "读板与恢复" },
  pipeline: { label: "三设备流水线" },
  flex: { label: "Flex 移液演示" },
  protein: { label: "蛋白表征" },
  "protein-pipeline": { label: "蛋白流水线" },
  [DNA_RAIL_AUTOMATION_ID]: { label: "DNA 自动化长轨（12 工位）" },
};
const flexStations = {
  liquid_handler: "单通道",
  liquid_handler_8ch: "8 通道",
  liquid_handler_96: "96 头",
};
const pipetteLabel = (pipette) => !pipette ? ""
  : pipette.channels === 96 ? "96 头（占两个安装位）"
  : pipette.channels === 8 ? "8 通道" : "单通道";
const policies = ["fixed", "agent", "review"];
const proteinStations = {
  protein_sec: { access: "收集器舱门", carrier: "进样瓶", readout: "模拟 SEC 色谱" },
  protein_bli: { access: "分析舱前罩", carrier: "样品板", readout: "模拟结合与解离曲线" },
  protein_nanodsf: { access: "毛细管抽屉", carrier: "毛细管芯片", readout: "模拟热转变曲线" },
};
const devices = {
  liquid_handler: ["移液工作站", "LH", "移液与孔内混匀"],
  liquid_handler_8ch: ["8 通道移液工作站", "LH8", "按列移液"],
  liquid_handler_96: ["96 头移液工作站", "LH96", "96 孔整板移液"],
  plate_shaker: ["微孔板混匀仪", "MX", "定时振荡"],
  incubated_shaker: ["加热摇床", "HS", "控温振荡"],
  plate_incubator: ["培养箱", "INC", "恒温高湿孵育"],
  centrifuge: ["离心机", "CF", "甩回挂壁液滴"],
  plate_sealer: ["封膜机", "SL", "热封膜"],
  plate_peeler: ["撕膜机", "PL", "去除封膜"],
  rgb_imager: ["RGB 成像站", "RGB", "按孔 RGB 成像"],
  cell_imager: ["细胞成像仪", "IMG", "模拟细胞覆盖率与计数"],
  absorbance_reader: ["吸光度读板仪", "OD", "按孔吸光度和荧光"],
  plate_mover: ["搬板机械臂", "ARM", "板位之间搬运"],
  arx_x5: ["ARX X5 机械臂", "X5", "六轴关节操作（RoboDojo 资产）"],
  qpcr_cycler: ["实时荧光定量 PCR 仪", "PCR", "模拟 Ct 与标准曲线"],
  microvolume_uv: ["微量 UV 分光光度计", "UV", "微量取样与 dsDNA 定量"],
  plate_washer: ["微孔板洗板机", "WSH", "96 孔整板注液与抽吸"],
  protein_sec: ["蛋白纯化与 SEC", "SEC", "UV 色谱与馏分收集"],
  protein_bli: ["BLI 分析仪", "BLI", "结合与解离光学响应"],
  protein_nanodsf: ["nanoDSF 热稳定性仪", "DSF", "内源荧光热转变"],
  agilent_hplc1260: ["高效液相色谱仪", "LC", "梯度分离与紫外检测"],
  thermo_orbitrapexploris: ["高分辨液质联用仪", "MS", "UHPLC 分离与精确质量"],
  agilent_1290infinity: ["GPC/SEC 液相色谱", "SEC", "体积排阻、紫外与示差检测"],
  sciex_pa800: ["毛细管电泳仪", "CE", "CE-SDS 筛分电泳"],
  agilent_gc8890b: ["气相色谱仪", "GC", "程序升温与 FID 检测"],
  agilent_hs8697: ["顶空进样器", "HSS", "顶空平衡并进样到 GC"],
  cytiva_biacoret200: ["表面等离子共振仪", "SPR", "结合动力学与亲和力"],
  ta_dsc2500: ["差示扫描量热仪", "DSC", "热转变温度与焓"],
  malvern_peaqitc_automated: ["自动等温滴定量热仪", "ITC", "结合计量比、KD 与焓"],
  wyatt_dynapro_pr3: ["板式动态光散射仪", "DLS", "流体力学半径与聚集"],
  unchained_uncle: ["蛋白稳定性平台", "UNC", "荧光重心、SLS 与 DLS 热扫描"],
  proteinsimple_maurice: ["全自动毛细管电泳", "CE", "iCIEF 电荷变体与 CE-SDS 纯度"],
  thermo_dionexintegrion: ["离子色谱仪", "IC", "抑制电导检测阴离子"],
  agilent_1260sfc: ["超临界流体色谱仪", "SFC", "CO2 加改性剂，手性拆分"],
  shimadzu_icpms2030: ["电感耦合等离子体质谱仪", "ICP", "元素杂质与内标校正"],
  elementar_varioel: ["CHNS 元素分析仪", "EA", "燃烧法测 C、H、N、S"],
  shimadzu_tocl: ["总有机碳分析仪", "TOC", "TC、IC、TOC 与 NPOC"],
  biotage_extrahera: ["自动固相萃取仪", "SPE", "正压固相萃取，洗脱液接液相"],
  binder_kbf: ["恒温恒湿箱", "KBF", "程序控温控湿稳定存放"],
  antonpaar_monowave400: ["微波合成反应器", "MW", "密封瓶微波加热与压力监测"],
  syrris_asiadiscovery: ["连续流化学系统", "FLW", "芯片反应器、背压与分段收集"],
  radleys_mya4: ["平行反应工作站", "MYA", "四个独立温区与搅拌"],
  biotage_selekt: ["自动快速色谱", "FLS", "梯度洗脱与紫外触发收集"],
  cem_libertyblue: ["微波多肽合成仪", "SPP", "逐循环脱保护与偶联"],
  cytiva_oligosynt: ["寡核苷酸合成仪", "OLI", "固相循环与三苯甲基监测"],
  mermade_192e: ["MerMade 192E 合成仪", "MM192", ""],
  agilent_5400: ["片段分析仪", "FA54", ""],
  qubit_flex: ["荧光定量仪", "QBF", ""],
  seqstudio: ["遗传分析仪", "SEQ", ""],
  liconic_stx44_dc2sa: ["自动化冷藏柜（4 °C）", "STX4", ""],
  liconic_stx44_dfsa: ["自动化冷冻柜（-20 °C）", "STX20", ""],
  bd_facsariaiii: ["BD FACSAria III 流式细胞分选仪", "FACS", "多色荧光检测与流式细胞分选"],
  cedex_hires: ["高分辨细胞计数与活率分析仪", "CDX", "台盼蓝图像法细胞计数与活率"],
  kingfisher_flex: ["全自动磁珠纯化仪", "KFF", "96 孔磁棒核酸与蛋白提取"],
  nephelostar_plus: ["微孔板激光浊度仪", "NEP", "96/384 孔板浊度与溶解度筛选"],
  powder_dosing_station: ["自动固体加粉站", "PWD", "高精度微克级自动固体称量分配"],
  tube_decapper: ["自动单管开关盖机", "CAP", "螺口冻存管自动开盖与锁盖"],
  vacuum_concentrator: ["离心真空浓缩仪", "VAC", "低温减压离心蒸发浓缩"],
  acoustic_dispenser: ["声波移液工作站", "ECH", "纳升级无接触声波液体转移"],
  reagent_dispenser: ["多通道试剂分液器", "DSP", "蠕动泵高速整板试剂分液"],
  gridion_mk1: ["纳米孔测序仪", "GRD", ""],
  metrohm_omnis: ["全自动电位滴定仪", "OMN", "多样本自动电位与酸碱滴定"],
  metrohm_899: ["库仑法卡尔费休水分仪", "KF", "炉法顶空加热微量水分测定"],
  mt_mp70: ["全自动熔点仪", "MP", "光学透射法自动熔点与熔程测定"],
  ta_tga5500: ["热重分析仪", "TGA", "程序控温质量变化与热分解分析"],
  sms_dvs: ["动态水分吸附分析仪", "DVS", "程序湿度等温吸湿与脱湿曲线"],
  rigaku_xrd: ["台式 X 射线衍射仪", "XRD", "粉末晶体衍射与物相分析"],
  buchi_lyo: ["冷冻干燥机", "LYO", "控温搁板真空冷冻干燥"],
  ignite: ["微流控纳米颗粒合成仪", "IGN", "微流控脂质纳米颗粒（LNP）包封"],
  planar_motor_platform: ["平面磁浮台", "PM", ""],
  maglev_line: ["磁悬浮环线", "MAG", ""],
  rail_arm: ["导轨穿梭站", "RAIL", ""],
  pf400_z750: ["PreciseFlex 400 机械臂（750 mm）", "PF75", ""],
  pf400_z1160: ["PreciseFlex 400 机械臂（1160 mm）", "PF11", ""],
  pf400_ext_z1160: ["PreciseFlex 400 加长臂（1160 mm）", "PFE", ""],
  plate_hotel: ["通用台式板库", "HTL", ""],
  ufactory_xarm6: ["UFACTORY xArm 6 协作机械臂", "XA6", ""],
  hamilton_microlab_star: ["自动移液工作站", "STAR", ""],
  beckman_biomek_i5_i7: ["自动移液工作站", "BIO", ""],
  tecan_fluent_evo: ["自动移液工作站", "TEC", ""],
  integra_viaflo_96: ["96 通道电动移液仪", "V96", ""],
  spt_dragonfly_discovery: ["非接触微孔板分液仪", "DF", ""],
  spt_mosquito_hv: ["正排量微量移液仪", "HV", ""],
  unchained_big_tuna: ["缓冲液置换浓缩仪", "BT", ""],
  carterra_lsa_lsaxt: ["高通量表面等离子体共振仪", "LSA", ""],
  revvity_labchip_gxii_touch: ["微流控毛细管电泳分析仪", "GX", ""],
  telesis_bioxp_9600: ["全自动核酸生物打印合成仪", "BXP", ""],
  thermo_cytomat_incubator: ["自动化微孔板培养箱", "CYT", ""],
  agilent_vspin_centrifuge: ["自动化微孔板离心机", "VSP", ""],
  bionex_hig_centrifuge: ["自动化高速微孔板离心机", "HIG", ""],
  inheco_scila_odtc_thermoshake: ["模块化培养热循环与振荡套件", "SCT", ""],
  waters_halo_aura_plus: ["微孔板亚可见颗粒成像分析仪", "AUR", ""],
};
const panelDisplay = (item) => item?.view?.panel_display || null;
// Catalogue groups in the instrument area, in sidebar order. Unlisted instruments fall into 其他.
const roles = [
  ["液体处理", ["liquid_handler", "liquid_handler_8ch", "liquid_handler_96", "acoustic_dispenser", "reagent_dispenser",
    "integra_viaflo_96", "spt_dragonfly_discovery", "spt_mosquito_hv"]],
  ["自动移液工作站", ["hamilton_microlab_star", "beckman_biomek_i5_i7", "tecan_fluent_evo"]],
  ["板处理", ["plate_shaker", "incubated_shaker", "plate_incubator", "centrifuge", "plate_sealer", "plate_peeler", "plate_washer", "tube_decapper", "plate_hotel",
    "thermo_cytomat_incubator", "agilent_vspin_centrifuge", "bionex_hig_centrifuge", "inheco_scila_odtc_thermoshake"]],
  ["检测", ["absorbance_reader", "rgb_imager", "cell_imager", "qpcr_cycler", "microvolume_uv", "unchained_lunatic", "protein_bli", "protein_nanodsf",
    "waters_halo_aura_plus"]],
  ["色谱与分离", ["agilent_hplc1260", "thermo_orbitrapexploris", "agilent_1290infinity", "sciex_pa800", "agilent_gc8890b", "agilent_hs8697", "thermo_dionexintegrion", "agilent_1260sfc", "protein_sec",
    "revvity_labchip_gxii_touch"]],
  ["生物物理", ["cytiva_biacoret200", "ta_dsc2500", "malvern_peaqitc_automated", "malvern_peaqdsc_automated", "wyatt_dynapro_pr3", "unchained_uncle", "unchained_stunner", "unchained_aunty", "proteinsimple_maurice",
    "carterra_lsa_lsaxt"]],
  ["理化分析", ["shimadzu_icpms2030", "elementar_varioel", "shimadzu_tocl", "metrohm_omnis",
    "metrohm_899", "mt_mp70", "ta_tga5500", "sms_dvs", "rigaku_xrd", "nephelostar_plus"]],
  ["样品制备", ["biotage_extrahera", "kingfisher_flex", "powder_dosing_station", "vacuum_concentrator", "buchi_lyo", "binder_kbf", "ignite", "unchained_sunscreen",
    "unchained_big_tuna"]],
  ["细胞分析", ["bd_facsariaiii", "cedex_hires"]],
  ["合成与纯化", ["antonpaar_monowave400", "syrris_asiadiscovery", "radleys_mya4", "hte_96well_reactor", "biotage_selekt", "cem_libertyblue", "cytiva_oligosynt"]],
  ["DNA 链", ["mermade_192e", "agilent_5400", "qubit_flex", "seqstudio", "gridion_mk1", "liconic_stx44_dc2sa", "liconic_stx44_dfsa",
    "telesis_bioxp_9600"]],
  ["搬运", ["plate_mover", "arx_x5", "ufactory_xarm6", "pf400_z750", "pf400_z1160", "pf400_ext_z1160"]],
  ["产线", ["maglev_line", "rail_arm", "planar_motor_platform"]],
  ["其他", []],
];
const roleOf = (id) => roles.find(([, ids]) => ids.includes(id))?.[0] || "其他";
// A run always uses its original layout. Never assign a small workcell to a
// visually similar production line just because the two share an instrument.
const demoFor = {
  ...Object.fromEntries(Object.keys(flexStations).map(device => [device, { view: "demo", id: "flex", device }])),
  ...Object.fromEntries(Object.keys(proteinStations).map(device => [device, { view: "demo", id: "protein", device }])),
  absorbance_reader: { view: "demo", id: "reader" },
};
const cellDemoFor = {
  rail_arm: { view: "demo", id: DNA_RAIL_AUTOMATION_ID },
};
const recordingsFor = {
  l5_biofoundry_hall: ["foundry_optics", "l5_sirna_lnp_recorded"],
  plate_analysis_cell: ["schedule_two_plates", "device_fault_recovery", "unknown_wide_range"],
  screening_cell: ["serial_dilution_adaptive", "serial_dilution_blind"],
  pipeline: ["pipeline"],
  absorbance_reader: ["reader"],
};
const replayOwner = new Map(Object.entries(recordingsFor)
  .flatMap(([owner, ids]) => ids.map(id => [id, owner])));

function labOwner(next) {
  if (next.view === "replay") return next.from === "lab" ? replayOwner.get(next.id) : null;
  if (next.view === "demo") {
    if (next.id === "reader") return "absorbance_reader";
    if (next.id === DNA_RAIL_AUTOMATION_ID) return "rail_arm";
    if (next.device) return next.device;
  }
  return next.id;
}
// dna_chain_assets.toml stores envelope_whd_mm and closed_envelope_whd_mm as [width, depth, height].
const wdhEnvelopeDevices = new Set([
  "mermade_192e",
  "agilent_5400",
  "qubit_flex",
  "seqstudio",
  "gridion_mk1",
  "liconic_stx44_dc2sa",
  "liconic_stx44_dfsa",
]);
const specLabels = {
  envelope_whd_mm: ["外廓（宽 × 高 × 深）", (v) => `${v.join(" × ")} mm`],
  closed_envelope_whd_mm: ["闭合外廓（宽 × 高 × 深）", (v) => `${v.join(" × ")} mm`],
  collector_envelope_whd_mm: ["收集器外廓（宽 × 高 × 深）", (v) => `${v.join(" × ")} mm`],
  open_height_mm: ["全开高度", (v) => `${v} mm`],
  door_open_width_mm: ["开门宽度", (v) => `${v} mm`],
  orbit_diameter_mm: ["振荡轨道直径", (v) => `${v} mm`],
  uv_wavelength_nm: ["UV 检测波长", (v) => `${v} nm`],
  wavelengths_nm: ["波长", (v) => v.map((nm) => `${nm} nm`).join(" / ")],
  wavelength_range_nm: ["光学波长范围", (v) => `${v.join(" 至 ")} nm`],
  wells: ["孔数", String],
  flow_range_ml_min: ["流速范围", (v) => `${v.join(" 至 ")} mL/min`],
  max_pressure_bar: ["最高压力", (v) => `${v} bar`],
  injection_volume_ul: ["进样体积", (v) => `${v.join(" 至 ")} µL`],
  vial_positions: ["进样盘位数", String],
  column_temperature_max_c: ["柱温上限", (v) => `${v} °C`],
  mass_range_mz: ["质量范围", (v) => `m/z ${v.join(" 至 ")}`],
  resolution_at_mz200: ["分辨率（m/z 200）", (v) => v.join(" 至 ")],
  max_scan_rate_hz: ["最高扫描速度", (v) => `${v} Hz`],
  rid_range_riu: ["示差量程", (v) => `±${v * 1e6} µRIU`],
  voltage_range_kv: ["分离电压", (v) => `${v.join(" 至 ")} kV`],
  current_range_ua: ["电流", (v) => `${v.join(" 至 ")} µA`],
  pressure_range_psi: ["压力", (v) => `${v.join(" 至 ")} psi`],
  capillary_temperature_c: ["毛细管温度", (v) => `${v.join(" 至 ")} °C`],
  sample_positions: ["样品位", String],
  buffer_positions: ["缓冲液位", String],
  oven_max_c: ["柱温箱上限", (v) => `${v} °C`],
  oven_ramps: ["程序升温段数", String],
  split_ratio_max: ["最大分流比", (v) => `${v}:1`],
  inlet_max_c: ["进样口上限", (v) => `${v} °C`],
  inlet_pressure_max_psi: ["柱前压上限", (v) => `${v} psig`],
  fid_data_rate_max_hz: ["FID 最高采样", (v) => `${v} Hz`],
  tray_positions: ["托盘位数", String],
  oven_positions: ["炉位数", String],
  vial_sizes_ml: ["顶空瓶", (v) => `${v.join(" / ")} mL`],
  temperature_max_c: ["温区上限", (v) => `${v} °C`],
  pressure_max_psi: ["压力上限", (v) => `${v} psi`],
  shake_levels: ["振荡档位", (v) => `${v} 档`],
  flow_range_ul_min: ["流速范围", (v) => `${v.join(" 至 ")} µL/min`],
  analysis_temperature_c: ["分析温度", (v) => `${v.join(" 至 ")} °C`],
  flow_cells: ["流通池", String],
  data_rates_hz: ["采样频率", (v) => `${v.join(" / ")} Hz`],
  noise_ru: ["基线噪声", (v) => `${v} RU`],
  autosampler_positions: ["自动进样位", String],
  temperature_range_c: ["温度范围", (v) => `${v.join(" 至 ")} °C`],
  baseline_flatness_uw: ["基线平直度", (v) => `≤ ${v} µW`],
  hermetic_pan_kpa: ["密封盘耐压", (v) => `${v} kPa`],
  cell_volume_ul: ["样品池", (v) => `${v} µL`],
  syringe_volume_ul: ["注射器", (v) => `${v} µL`],
  sample_volume_ul: ["每次取样", (v) => `${v} µL`],
  plates: ["板位", String],
  noise_ncal_s: ["噪声", (v) => `${v} ncal/s`],
  plate_formats: ["板型", (v) => `${v.join(" / ")} 孔`],
  laser_nm: ["激光", (v) => `${v} nm`],
  rh_range_nm: ["Rh 范围", (v) => `${v.join(" 至 ")} nm`],
  unis: ["Uni 位", String],
  cuvettes_per_uni: ["每个 Uni 微池数", String],
  cuvette_volume_ul: ["微池体积", (v) => `${v} µL`],
  ramp_rate_c_min: ["升温速率", (v) => `${v.join(" 至 ")} °C/min`],
  sls_nm: ["SLS 波长", (v) => `${v.join(" / ")} nm`],
  cartridge_injections_max: ["卡盒最多进样", String],
  cesds_detection_nm: ["CE-SDS 检测", (v) => `${v} nm`],
  max_power_w: ["最大功率", (v) => `${v} W`],
  back_pressure_bar: ["背压范围", (v) => `${v.join(" 至 ")} bar`],
  zones: ["温区", String],
  vessel_volume_ml: ["反应瓶体积", (v) => `${v.join(" 至 ")} mL`],
  stirring_rpm: ["搅拌速度", (v) => `${v.join(" 至 ")} rpm`],
  rack_positions: ["馏分位", String],
  scale_mmol: ["合成规模", (v) => `${v.join(" 至 ")} mmol`],
  scale_umol: ["合成规模", (v) => `${v.join(" 至 ")} µmol`],
};
const instrumentName = (id, fallback) => devices[id]?.[0] || fallback || id;
const instrumentDisplayName = (item) => instrumentName(item.id, item.label);
const distinctDisplayName = (name, displayName) => (displayName && displayName.trim() !== name.trim() ? displayName : "");
function formatSpecRow(deviceId, key, value) {
  const [defaultLabel, format] = specLabels[key];
  let label = defaultLabel;
  if (wdhEnvelopeDevices.has(deviceId)) {
    if (key === "envelope_whd_mm") label = "外廓（宽 × 深 × 高）";
    else if (key === "closed_envelope_whd_mm") label = "闭合外廓（宽 × 深 × 高）";
  }
  return [label, format(value)];
}
function summaryRow(item) {
  const previewSummary = panelDisplay(item)?.preview_summary;
  if (previewSummary) return ["3D 预览状态", previewSummary, { prose: true }];
  const detail = devices[item.id]?.[2] || (item.capabilities || []).join(" / ");
  if (item.implementation === "catalog_preview" || item.implementation === "catalog_only") {
    return detail ? ["能力", detail] : null;
  }
  return ["能力", detail];
}
// One status vocabulary for every page. Tones (shell.css .pill): idle and paused are neutral,
// running is blue, done is green, faulted is red, attention (a hold for human review) is orange.
const activityLabels = {
  transfer_started: "转运中", pipette_started: "配液中", read_started: "读板中",
  measurement_started: "测量中",
};
const faultLabels = {
  read_failed: "读板故障", transfer_failed: "转运故障", workflow_halted: "已停机",
  measurement_failed: "测量故障",
};
const implementationLabels = {
  runnable_example: "可运行示例", behavior_model: "命令行行为模型", definition: "设备定义",
  catalog_preview: "仅目录预览",
  catalog_only: "仅目录",
};
const behaviourTone = { runnable_example: "ok", behavior_model: "ok" };
const eventLabels = {
  initial: "读板仪就绪", tray_opened: "打开托盘", tray_closed: "关闭托盘", plate_loaded: "装入样品板",
  read_started: "开始读板", read_completed: "读板完成", read_failed: "读板失败，样品板保留",
  recovered: "设备恢复", plate_unloaded: "卸板，演示完成",
  workflow_ready: "流水线就绪", workflow_completed: "流水线完成",
  pipette_started: "开始配液", pipette_completed: "配液完成",
  transfer_started: "取板", transfer_completed: "放板",
  transfer_failed: "转运失败", workflow_halted: "流水线停机",
};
const flexEvents = {
  workflow_ready: "移液演示就绪",
  workflow_completed: "移液演示完成",
  workflow_halted: "移液演示停机",
};
const proteinEvents = {
  initial: "仪器就绪", access_opened: "打开装载口", sample_loaded: "载具就位",
  access_closed: "关闭装载口", measurement_started: "开始测量",
  measurement_completed: "测量完成", measurement_failed: "测量失败",
  cassette_extended: "抽出 F9-C 卡匣托架", cassette_retracted: "收回 F9-C 卡匣托架",
  cradle_raised: "RA-I 竖起 384 孔板", cradle_lowered: "RA-I 放平 384 孔板",
  chip_filled: "RA-I 倾斜工位装芯片", chip_lid_seated: "安装毛细管盖",
  agent_decision: "规则 Agent 决策",
};
const stationLabels = {
  flex: "Flex", arm: "PreciseFlex 400", operator: "人工交接",
  sec: "ÄKTA / F9-C", bli: "Octet RH16", panta: "Prometheus Panta", rai: "RA-I", agent: "规则 Agent",
};
const carrierLabels = {
  stock: "原样与空白", vial: "SEC 进样瓶", fractions: "馏分收集板",
  assay: "BLI 样品板", rai_plate: "RA-I 384 孔板", chip: "毛细管芯片", lid: "毛细管压盖",
};
const publicReplays = new Map([...document.querySelectorAll("a[data-public-replay]")]
  .map(link => [link.dataset.replay, link.querySelector("b")]));
const isTrajectory = route => route?.view === "replay" && route.id === "trajectory";
const inFrame = route => isTrajectory(route) || (route?.view === "replay" && publicReplays.has(route.id));
let archiveFrame = null, trajectoryFrame = null;

function syncArchive() {
  if (!archiveFrame) return;
  archiveFrame.title = isTrajectory(staged) ? localize("Agent 轨迹") : publicReplays.get(staged.id).textContent;
  archiveFrame.contentWindow?.setReplayLanguage?.(isEnglish() ? "en" : "zh");
}

// Keep a single in-memory viewer while changing tabs. No file contents go to the panel server.
function showTrajectory() {
  if (!trajectoryFrame) {
    trajectoryFrame = document.createElement("iframe");
    trajectoryFrame.id = "trajectory-frame";
    trajectoryFrame.src = "./trajectory.html?embed=1&lang=" + (isEnglish() ? "en" : "zh");
    trajectoryFrame.addEventListener("load", () => {
      if (archiveFrame === trajectoryFrame) syncArchive();
    });
    document.body.append(trajectoryFrame);
  }
  trajectoryFrame.hidden = false;
  archiveFrame = trajectoryFrame;
  syncArchive();
}

for (const type of ["dragover", "drop"]) {
  document.addEventListener(type, event => {
    if (!trajectoryFrame || trajectoryFrame.hidden || !event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    if (type === "drop") trajectoryFrame.contentWindow?.importTraceFiles?.([...event.dataTransfer.files]);
  });
}

// ---------------------------------------------------------------- routes

// A route is { view, id?, device?, policy? }. A URL without an id (/?view=demo, /?view=instrument,
// /) names the area; resolve() picks its item: the one last opened there, else the first in the list.
function parseRoute(search) {
  const query = new URLSearchParams(search);
  // Pre-navigation URLs (/?demo=..., /?asset=...): serve_panel.py redirects them, this covers other servers.
  if (!query.has("view") && query.has("asset") && !query.has("demo")) return { view: "instrument", id: query.get("asset") };
  if (!query.has("view") && !query.has("demo")) return { view: "overview" };
  const rawView = query.get("view");
  if (rawView === "replay") {
    const id = query.get("id");
    if (!id) return { view: "replay" };
    if (id === "trajectory") return { view: "replay", id };
    return {
      view: "replay", id: replayOwner.has(id) ? id : "pipeline",
      from: query.get("from") === "lab" && replayOwner.has(id) ? "lab" : undefined,
    };
  }
  if (rawView === "overview") return { view: "overview" };
  if (rawView === "pipetting") {
    const id = query.get("id");
    return { view: "pipetting", id: isPipette(id) ? id : undefined };
  }
  if (rawView === "world") {
    const rawId = query.get("id") || query.get("world");
    if (!rawId) return { view: "world" };
    try {
      return { view: "world", id: validateWorldKey(rawId) };
    } catch {
      return { view: "demo", id: "reader", fallbackNotice: `统一世界参数「${rawId}」不合法，已回退至默认演示。` };
    }
  }
  // The instruments area opens on the overview; an id opens that instrument.
  if (rawView === "instrument") {
    const id = query.get("id");
    return id ? { view: "instrument", id, preview: query.get("preview") || undefined } : { view: "overview" };
  }
  if (rawView === "demo" && !query.get("id")) return { view: "demo" };
  const unknownView = Boolean(rawView && rawView !== "demo");
  const requested = rawView === "demo" ? query.get("id") : query.get("demo");
  // Existing bookmarks and saved selections now open the full rail demonstration.
  const id = requested === "dna-empty-line" ? DNA_RAIL_AUTOMATION_ID : requested;
  const validDemo = Boolean(id && (Object.hasOwn(DEMOS, id) || Object.hasOwn(WORKCELLS, id)));
  const route = { view: "demo", id: validDemo ? id : "reader" };
  if (unknownView) route.fallbackNotice = `未识别的页面参数「${rawView}」，已切换至默认演示。`;
  else if (id && !validDemo) route.fallbackNotice = `未找到演示「${id}」，已回退至默认演示。`;
  if (route.id === "flex") {
    route.device = Object.hasOwn(flexStations, query.get("device")) ? query.get("device") : "liquid_handler_8ch";
  }
  if (route.id === "protein") {
    route.device = Object.hasOwn(proteinStations, query.get("device")) ? query.get("device") : "protein_sec";
  }
  if (route.id === "protein-pipeline") route.policy = policies.includes(query.get("policy")) ? query.get("policy") : "fixed";
  return route;
}

function routeUrl(route) {
  const { view, id, device, policy, preview, from } = route;
  return "/?" + new URLSearchParams(Object.entries({ view, id, device, policy, preview, from })
    .filter(([, value]) => value !== undefined));
}

function remember(route) {
  if (route.view === "world" || route.view === "pipetting") return;
  if (route.view === "replay") {
    if (route.from === "lab") {
      const owner = replayOwner.get(route.id);
      byId("area-lab").href = routeUrl({ view: demoFor[owner] ? "instrument" : "demo", id: owner });
    }
    route = { view: "replay", id: route.id };
  } else byId("area-lab").href = routeUrl(route);
  remembered[route.view] = route;
  try {
    localStorage.setItem(`llb.route.${route.view}`, routeUrl(route));
  } catch { /* storage unavailable: the stage falls back to this session's memory */ }
}

function recalled(view, fallback) {
  try {
    const url = localStorage.getItem(`llb.route.${view}`);
    if (url?.startsWith("/?view=")) {
      const route = parseRoute(url.slice(1));
      if (route.view === view && route.id) return { ...route, from: undefined };
    }
  } catch { /* storage unavailable */ }
  return fallback;
}

const remembered = {
  replay: recalled("replay", null),
  demo: recalled("demo", null),
  instrument: recalled("instrument", null),
};

// The first row of an area's list (the instrument list in its role order once the catalogue is in).
function firstItem(view) {
  if (view === "replay") return { view, id: "pipeline" };
  if (view === "demo") return { view, id: "reader" };
  return { view, id: catalogue ? orderedCatalogue()[0]?.id || roles[0][1][0] : roles[0][1][0] };
}

const resolve = (next) => next.id || ["overview", "world", "pipetting"].includes(next.view)
  ? next : remembered[next.view] || firstItem(next.view);

// ---------------------------------------------------------------- view state

let scene, sceneError, catalogue, route, staged, stagedKey = null;
let worldController = null;
let closePipetting;
let overviewInput = null, pointerOrigin = null, locatedRow = null;
const worldActive = () => staged?.view === "world" && Boolean(worldController?.isReady());
let gen = 0; // view generation: every async continuation compares its captured value with this
let recording = null, frame = 0;
const inReplay = () => staged?.view === "replay";
let current = null, playing = false, busy = false, timer = null;
let selectedRead, latestRead, instrument = null, query = "", revealed = null;
// Flags of the open demo, set by openDemo.
let demo = null, proteinPipeline = false, pipeline = false, protein = false, flexDemo = false;
let proteinId = "protein_sec", flexAsset = "liquid_handler_8ch", proteinPolicy = "fixed", endpoint = "/api";

const isReview = (event) => proteinPipeline && event.event === "workflow_halted" && event.active_device === "agent";

// Status of the run as a whole, in this order: a fault or review hold, completion, a fresh run that
// has not started, a run stopped part way (playback paused or single steps),
// then the activity under way. Events between activities (a tray opening, a carrier set down) read
// "in progress". Every demo uses this one function.
function runStatus() {
  const { state, events, done } = current;
  if (isReview(state)) return ["attention", "留样复核"];
  if (faultLabels[state.event]) return ["faulted", faultLabels[state.event]];
  if (done) return ["done", "已完成"];
  if (events.length <= 1 && !playing) return ["idle", "就绪"];
  if (!playing) return ["paused", "已暂停"];
  return ["running", activityLabels[state.event] || "进行中"];
}

function eventTone(event) {
  if (isReview(event)) return "attention";
  if (faultLabels[event.event]) return "faulted";
  if (activityLabels[event.event]) return "running";
  return "idle";
}

function renderBadge() {
  if ((staged?.view === "demo" || inReplay()) && current) setBadge(byId("model-state"), ...runStatus());
}

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label !== undefined) setText(node, label);
  if (className) node.className = className;
  return node;
}

function pill(state, label) {
  const node = element("span", label, "pill");
  node.dataset.state = state;
  return node;
}

// Loading and load failures, shown only while the stage has no model (a switch clears the stage first).
function viewNotice(message, en) {
  byId("view-notice").hidden = !message;
  setText(byId("view-notice"), message || "", en);
}

// Bound GLB nodes the model lacks: a small amber pill on the stage; the model itself still shows.
function viewWarning(missing = []) {
  const node = byId("view-warning");
  node.hidden = !missing.length;
  setText(node, missing.length ? `模型缺少 ${missing.length} 个绑定部件` : "");
  setLabel(node, "title", missing.length ? `GLB 中找不到：${missing.join("、")}` : "");
}

function showError(error, { routeNotice = false } = {}) {
  const node = byId("notice");
  setText(node, error.message);
  if (routeNotice) node.dataset.routeNotice = "true";
  else delete node.dataset.routeNotice;
  node.hidden = false;
}

function setBadge(node, state, label) {
  node.dataset.state = state;
  setText(node, label);
}

const portName = (id) => current.layout.ports[id]?.label
  || ({ "arm.gripper": "PreciseFlex 400 夹爪", "flex.slot_d2": "Flex D2", "flex.destination": "Flex 目标板位" })[id]
  || id || "未确认板位";
const routeName = (source, target) => `${portName(source)} → ${portName(target)}`;

function rows(target, readings) {
  target.replaceChildren(...readings.map(([key, value, options]) => {
    const isProse = Boolean(options?.prose)
      || (!(value instanceof Node) && (key === "型号依据与仿真假设" || String(value).length >= 36));
    const row = element("div", undefined, isProse ? "row row--prose" : "row");
    const detail = element("dd");
    detail.append(value instanceof Node ? value : textNode(String(value), options?.en));
    if (options?.original) {
      const source = element("details", undefined, "source-note");
      const original = document.createElement("p");
      original.lang = "zh-CN";
      original.textContent = value;
      source.append(element("summary", "Original note in Chinese"), original);
      detail.append(source);
    }
    row.append(element("dt", key), detail);
    return row;
  }));
}

function stageFooterText() {
  const touch = matchMedia("(pointer: coarse)").matches || matchMedia("(max-width: 760px)").matches;
  return touch ? "单指拖动旋转 · 双指拖动平移与缩放" : "拖动旋转 · 右键拖动平移 · 滚轮缩放";
}

function syncStageFooter() {
  const footer = byId("stage-footer");
  const text = stageFooterText();
  if (footer) setText(footer, text);
}

// The camera centres the model in the stage area the two floating cards leave free: right of the list
// card, left of the detail card (or of nothing, while the detail card is folded to its title bar).
// The device pills stop short of the widest capsule row; the detail card sits below the capsules.
function updateInsets() {
  if (staged?.view === "pipetting") {
    scene?.setInsets({});
    return;
  }
  const gap = 12;
  const tools = byId("tools");
  // The detail card holds every control and starts at the top, so the quick-pick row stops at its left edge.
  const widest = Math.max(0, ...[...tools.children].filter((node) => node.offsetParent)
    .map((node) => node.getBoundingClientRect().width));
  document.body.style.setProperty("--tools-w", `${Math.ceil(widest)}px`);
  const detail = byId("detail");
  // The 3D view is framed beside the card as if it were open, folded or not: folding then moves nothing in the
  // scene. When the layout changes, only the default camera is reframed.
  const card = byId("card").getBoundingClientRect();
  const overview = staged?.view === "overview" || isWorkcell(staged);
  // Narrow windows (760px and less, where two 360px cards no longer fit side by side): the list card sits at
  // the top and the detail card in a fixed-height sheet at the bottom (panel.css). The sheet (#tools) keeps
  // its height whether the detail card is open or folded, so the 3D view is framed above the open card and
  // folding moves nothing in the scene, as in the wide layout.
  const stacked = Boolean(staged) && matchMedia("(max-width: 760px)").matches;
  const left = stacked ? gap : card.right + gap;
  const right = detail.hidden || stacked ? gap : innerWidth - detail.getBoundingClientRect().left + gap;
  document.body.style.setProperty("--free-left", `${Math.round(left)}px`);
  document.body.style.setProperty("--free-right", `${Math.round(right)}px`);
  const bottom = !stacked ? 48 : overview ? innerHeight - card.top + 24
    : detail.hidden ? gap : innerHeight - tools.getBoundingClientRect().top + gap;
  // Below the list card: the demo's device pills, then the stage chips, then the free area.
  let top = isWorkcell(staged) ? Math.max(76, byId("workcell-tools").getBoundingClientRect().bottom + gap)
    : overview ? 76 : stacked ? card.bottom + gap : 68;
  document.body.style.setProperty("--free-top", `${Math.round(top)}px`);
  const strip = byId("device-strip");
  if (stacked && !overview && !strip.hidden) top = strip.getBoundingClientRect().bottom + gap;
  document.body.style.setProperty("--stage-top", `${Math.round(stacked && !overview ? top : 60)}px`);
  document.body.style.setProperty("--free-bottom", `${Math.round(bottom)}px`);
  syncStageFooter();
  scene?.setInsets({ left, right, top, bottom });
}

// ---------------------------------------------------------------- navigation

// Every URL the panel shows names its item, so back, forward and reload restore the selection.
function navigate(next, { replace = false } = {}) {
  next = resolve(next);
  const url = stageUrl(routeUrl(next));
  if (replace) history.replaceState(null, "", url);
  else if (location.pathname + location.search !== url) history.pushState(null, "", url);
  open(next);
}

// Open a route: select its row and show its item. Selecting the item already shown keeps the stage (and a
// demo's run) as it is; anything else replaces the stage atomically.
async function open(next) {
  route = next;
  remember(next);
  const key = routeUrl(next);
  if (key === stagedKey && (archiveFrame || current || instrument || worldActive() || scene?.overview || workcellReady() || dnaRailAutomationReady())) {
    if (next.fallbackNotice) showError({ message: next.fallbackNotice }, { routeNotice: true });
    renderCard();
    return;
  }
  const keepWorkcellView = staged?.view === "demo" && next.view === "demo"
    && staged.id === next.id && next.id === "protein-pipeline";
  const g = ++gen;
  closePipetting?.();
  closePipetting = null;
  if (archiveFrame && archiveFrame === trajectoryFrame) {
    archiveFrame.contentWindow?.pauseTrajectory?.();
    archiveFrame.hidden = true;
  } else archiveFrame?.remove();
  archiveFrame = null;
  document.body.toggleAttribute("data-archive", inFrame(next));
  staged = next;
  stagedKey = key;
  recording = null;
  frame = 0;
  byId("replay-track").hidden = true;
  clearTimeout(timer);
  timer = null;
  current = null;
  playing = busy = false;
  scene?.setPlaybackActive(false);
  selectedRead = latestRead = undefined;
  instrument = null;
  demo = null;
  proteinPipeline = pipeline = protein = flexDemo = false;
  clearOverview();
  leaveWorkcell();
  worldController?.deactivate();
  scene?.clear({ keepWorkcellView });
  if (isWorkcell(staged)) document.body.dataset.view = "overview";
  else if (inReplay()) document.body.dataset.view = "demo";
  else document.body.dataset.view = staged.view === "world" ? "demo" : staged.view;
  document.body.toggleAttribute("data-hall", isWorkcell(staged) && WORKCELLS[staged.id].kind === "hall");
  if (staged.view === "world") document.body.dataset.worldView = "true";
  else delete document.body.dataset.worldView;
  byId("detail").hidden = ["overview", "pipetting"].includes(staged.view) || isWorkcell(staged) || inFrame(staged);
  resetSheet();
  if (next.fallbackNotice) showError({ message: next.fallbackNotice }, { routeNotice: true });
  renderCard();
  if (staged.view === "pipetting") {
    closePipetting = openPipetting({ scene, loadCatalogue, asset: staged.id, selectRoute(id) {
      route = staged = { view: "pipetting", id };
      stagedKey = routeUrl(route);
      history.replaceState(null, "", stageUrl(stagedKey));
    } });
    updateInsets();
    return;
  }
  if (isTrajectory(staged)) {
    showTrajectory();
    updateInsets();
    return;
  }
  if (inFrame(staged)) {
    // Isolate the recorded timeline, URL state and WebGL resources from the live scene.
    archiveFrame = document.createElement("iframe");
    archiveFrame.id = "archive-frame";
    archiveFrame.src = "./archive.html?run=" + encodeURIComponent(staged.id);
    syncArchive();
    document.body.append(archiveFrame);
    updateInsets();
    return;
  }
  if (isWorkcell(staged)) {
    await showWorkcellPreview(staged.id, scene, { notice: viewNotice, updateInsets, retry: () => open(next) });
  } else if (staged.view === "overview") await openOverview(g);
  else if (staged.view === "instrument") await openInstrument(g, staged.id);
  else if (staged.view === "world") await openWorld(g, staged);
  else await openDemo(g, staged);
}

// Everything a view writes into the detail card, capsules, device pills and stage goes back to its empty state here.
function resetSheet() {
  const noticeNode = byId("notice");
  noticeNode.hidden = true;
  delete noticeNode.dataset.routeNotice;
  viewNotice(sceneError);
  viewWarning();
  for (const id of ["plate-location", "device-strip", "demo-events", "instrument-details", "inspect-block", "inspect-toggle",
    "inspect-toggle-secondary", "inspect-row-secondary", "model-previews",
    "inspection-controls", "inspection-play-icon", "measurements", "result-data", "protein-data", "protein-fractions", "model-credit", "download",
    "protein-pipeline-case", "instrument-action"]) byId(id).hidden = true;
  for (const id of ["properties", "events", "device-strip", "result-tabs", "instrument-commands", "instrument-faults",
    "wells", "plate", "protein-legend", "protein-summary", "fraction-rows", "sel-chips"]) byId(id).replaceChildren();
  for (const id of ["plate-location", "event-count", "command-count", "fault-count"]) byId(id).textContent = "";
  setText(byId("results-title"), "吸光度");
  setLabel(byId("result-tabs"), "aria-label", "测量波长");
  byId("results-empty").hidden = false;
  setText(byId("results-empty"), "读板完成后显示按孔结果。");
  setInspectionOpen(false, { apply: false });
  setInspectionOpen(false, { apply: false, secondary: true });
  setCredit(null);
  byId("download").removeAttribute("href");
  setText(byId("model-title"), "加载中");
  byId("model-id").textContent = "";
  setText(byId("detail-title"), "状态");
  byId("clock").textContent = "0.0 s";
  setText(byId("step"), "单步");
  setText(byId("reset"), "重置");
  setLabel(byId("demo-controls"), "aria-label", "仿真演示控制");
  setLabel(byId("model-previews"), "aria-label", "选择模型预览");
  setBadge(byId("model-state"), "idle", "加载中");
  delete byId("scene").dataset.model;
  setLabel(byId("scene"), "aria-label", "3D 模型。拖动旋转，右键或双指拖动平移，滚轮或双指缩放");
  byId("demo-controls").hidden = staged.view !== "demo" && !inReplay() && staged.view !== "world";
  updateInsets();
  renderControls();
}

function setCredit(view) {
  const credit = byId("model-credit");
  credit.hidden = !view?.source_url;
  if (credit.hidden) credit.removeAttribute("href");
  else credit.href = view.source_url;
  setText(credit, "厂商资料");
}

function ensureWorldList() {
  let list = byId("world-list");
  if (!list) {
    list = element("div", undefined, "list");
    list.id = "world-list";
    setLabel(list, "aria-label", "统一世界列表");
    list.hidden = true;
    byId("lists").append(list);
  }
  return list;
}

// The list card: the area's list with the selected row tinted (and scrolled into view when the selection
// changes), and the detail card folded or not as last left in this area.
function renderLabActions(selected, owner) {
  const previous = byId("lab-list").querySelector(".lab-actions");
  if (previous) previous.remove();
  const row = byId("lab-list").querySelector(".has-actions");
  if (row) row.classList.remove("has-actions");
  if (!selected || !owner) return;
  const run = selected.dataset.instrument ? demoFor[owner] : cellDemoFor[owner];
  if (!run && !recordingsFor[owner] && !isPipette(owner)) return;
  const actions = element("div", undefined, "lab-actions");
  const add = (target, label, en, active) => {
    const link = element("a");
    setText(link, label, en);
    link.href = routeUrl(target);
    link.dataset.route = "";
    if (active) link.setAttribute("aria-current", "page");
    actions.append(link);
  };
  const running = staged.view === "demo" && staged.id !== owner;
  if (running || staged.from === "lab") {
    const label = selected.dataset.instrument ? "返回仪器" : "返回工作站";
    add(parseRoute(new URL(selected.href).search), label);
  }
  if (run) add(run, "交互运行", "Run", running);
  if (isPipette(owner)) add({ view: "pipetting", id: owner }, "移液实况", "Live pipetting");
  for (const id of recordingsFor[owner] || []) {
    const title = byId("replay-list").querySelector(`[data-replay="${id}"] b`).textContent;
    add({ view: "replay", id, from: "lab" }, `回放 · ${title}`, `Replay · ${title}`,
      inReplay() && staged.id === id);
  }
  selected.classList.add("has-actions");
  selected.after(actions);
}

function renderCard() {
  const area = route.view;
  const worldState = area === "world" ? worldController?.getState() : null;
  const lab = area !== "world" && area !== "pipetting" && (area !== "replay" || staged.from === "lab");
  const replay = area === "replay" && !lab;
  const owner = labOwner(staged);
  // Legacy line detail links keep their original scene and select the workcell row.
  const instrumentSelected = area === "instrument" ? roleOf(owner) !== "产线" : Boolean(demoFor[owner]);
  byId("card").dataset.area = lab ? "lab" : area;
  byId("area-lab").setAttribute("aria-selected", String(lab || area === "pipetting"));
  byId("area-replay").setAttribute("aria-selected", String(replay));
  byId("lab-list").hidden = !lab;
  byId("pipetting-list").hidden = area !== "pipetting";
  byId("replay-list").hidden = !replay;
  ensureWorldList().hidden = area !== "world";
  byId("search").hidden = !lab;
  if (!lab && query) setQuery("");
  let selected = null;
  for (const link of listRows(document)) {
    const matches = link.dataset.world ? area === "world" && link.dataset.world === (worldState?.worldKey || staged.id)
      : link.dataset.replay ? replay && link.dataset.replay === staged.id
      : lab && (link.id === "lab-overview" ? area === "overview"
        : owner && (instrumentSelected ? link.dataset.instrument : link.dataset.demo) === owner);
    if (matches) {
      link.setAttribute("aria-current", "page");
      selected = link;
    } else link.removeAttribute("aria-current");
  }
  if (lab) renderLabActions(selected?.hidden ? null : selected, owner);
  if (selected && revealed !== stagedKey && !selected.hidden && !selected.closest("details[hidden]")) {
    revealed = stagedKey;
    const section = selected.closest("details");
    if (section) section.open = true;
    reveal(selected);
  }
  const withModels = catalogue?.filter((item) => item.view.model || item.view.assembly).length;
  const implemented = catalogue?.filter((item) => behaviourTone[item.implementation]).length;
  byId("card-facts").hidden = area === "pipetting" || (lab && area !== "overview" && area !== "instrument");
  if (area === "replay") setText(byId("card-facts"), "本机示例 2 · 官网回放 7");
  else if (area === "world") {
    const count = worldState?.worlds?.length;
    if (count) setText(byId("card-facts"), `${count} 个已注册统一世界`, `${count} registered worlds`);
    else setText(byId("card-facts"), "统一世界显式视图");
  } else if (catalogue) {
    setText(byId("card-facts"), `${catalogue.length} 台目录 · ${implemented} 台行为已实现 · ${withModels} 台有 3D`,
      `${catalogue.length} instruments · ${implemented} modeled · ${withModels} in 3D`);
  } else setText(byId("card-facts"), "仪器目录");
  renderFold();
}

// Rows of the list on show, in order (all rows, for a root other than the card's scroller).
function listRows(root = byId(`${byId("card").dataset.area}-list`)) {
  if (!root) return [];
  return [...root.querySelectorAll("#lab-overview, #lab-pipetting, [data-demo], [data-replay], [data-instrument], [data-world]")]
    .filter(row => root === document || (!row.hidden && !row.closest("details:not([open]), [hidden]")));
}

// Scroll the list just enough to show a row (and the caption above the first row of a group).
function reveal(row) {
  const box = byId("scroll");
  if (row === listRows()[0]) {
    box.scrollTop = 0;
    return;
  }
  const area = box.getBoundingClientRect(), at = row.getBoundingClientRect();
  const actions = row.classList.contains("has-actions") ? row.nextElementSibling : null;
  const bottom = actions && actions.offsetHeight + at.height < area.height
    ? actions.getBoundingClientRect().bottom : at.bottom;
  const groupCaption = !row.previousElementSibling ? row.closest(".group")?.previousElementSibling : null;
  const topTarget = groupCaption?.classList.contains("caption") ? groupCaption.getBoundingClientRect().top - 6 : at.top - 8;
  if (topTarget < area.top) box.scrollTop = Math.max(0, box.scrollTop - (area.top - topTarget));
  else if (bottom > area.bottom - 8) box.scrollTop += bottom - area.bottom + 8;
}

// The route a list row selects. The item already shown keeps its station or policy.
function rowRoute(row) {
  if (row.id === "lab-overview") return { view: "overview" };
  if (row.id === "lab-pipetting") return { view: "pipetting" };
  if (row.dataset.replay) return { view: "replay", id: row.dataset.replay };
  if (row.dataset.world) return { view: "world", id: row.dataset.world };
  const view = row.dataset.demo ? "demo" : "instrument";
  const id = row.dataset.demo || row.dataset.instrument;
  return staged?.view === view && staged.id === id ? staged : parseRoute(new URL(row.href).search);
}

// ---------------------------------------------------------------- the detail card's fold

const folded = {};
for (const area of ["demo", "instrument", "replay", "world"]) {
  try {
    folded[area] = localStorage.getItem(`llb.detail.${area}`) === "folded";
  } catch {
    folded[area] = false;
  }
}

function renderFold() {
  const fold = Boolean(folded[route?.view]);
  const detail = byId("detail");
  const changed = detail.dataset.collapsed !== String(fold);
  detail.dataset.collapsed = String(fold);
  const toggle = byId("detail-toggle");
  toggle.setAttribute("aria-expanded", String(!fold));
  const label = fold ? "展开详情" : "收起详情";
  setLabel(toggle, "title", label);
  setLabel(toggle, "aria-label", label);
  if (changed) updateInsets();
}

function setFolded(fold) {
  folded[route.view] = fold;
  try {
    localStorage.setItem(`llb.detail.${route.view}`, fold ? "folded" : "open");
  } catch { /* storage unavailable: the fold lasts for this page only */ }
  renderFold();
}

function instrumentRow(item) {
  const link = element("a", undefined, "row-link");
  link.href = routeUrl({ view: "instrument", id: item.id });
  link.dataset.route = "";
  link.dataset.instrument = item.id;
  const text = element("span", undefined, "txt");
  const status = panelDisplay(item)?.status_label || implementationLabels[item.implementation] || item.implementation;
  const name = instrumentDisplayName(item);
  const sub = distinctDisplayName(name, item.view.display_name) || devices[item.id]?.[2];
  const subtitle = [sub, status].filter(Boolean);
  const small = element("small");
  setText(small, subtitle.join(" · "), subtitle.map(english).join(" · "));
  text.append(element("b", name), small);
  setLabel(link, "title", [name, ...subtitle].join(" · "), [name, ...subtitle].map(english).join(" · "));
  link.append(text);
  if (demoFor[item.id]) link.classList.add("runnable");
  return link;
}

// The catalogue in list order: role groups in sidebar order, catalogue order within a group.
function orderedCatalogue() {
  return roles.flatMap(([role]) => catalogue.filter((item) => roleOf(item.id) === role));
}

function captioned(title, items) {
  const block = element("div");
  const caption = element("p", undefined, "caption");
  caption.append(element("span", title), element("span", String(items.length), "count"));
  const group = element("div", undefined, "group");
  group.append(...items.map(instrumentRow));
  block.append(caption, group);
  return block;
}

// The instrument list: role groups, or while a query is typed, the matches as one group.
function renderInstrumentList() {
  if (!catalogue) return;
  const list = byId("instrument-list");
  const needle = query.toLowerCase();
  if (query) {
    const found = catalogue.filter((item) => {
      const display = panelDisplay(item);
      return [
        instrumentDisplayName(item), item.view.display_name, item.id,
        DEMOS[demoFor[item.id]?.id]?.label, demoFor[item.id] && "交互运行",
        item.label, roleOf(item.id), devices[item.id]?.[2], implementationLabels[item.implementation],
        display?.status_label, display?.coverage_badge, display?.preview_summary,
        display?.cli_modes, display?.runtime_coverage,
        ...item.capabilities,
      ].filter(Boolean).some(text => text.toLowerCase().includes(needle)
        || english(text).toLowerCase().includes(needle));
    });
    list.replaceChildren(...found.map(instrumentRow));
  } else {
    list.replaceChildren(...roles.map(([role]) => [role, catalogue.filter((item) => roleOf(item.id) === role)])
      .filter(([, items]) => items.length).map(([role, items]) => captioned(role, items)));
  }
  byId("lab-overview").hidden = Boolean(query);
  byId("lab-pipetting").hidden = Boolean(query);
  let total = 0;
  for (const section of byId("lab-list").querySelectorAll("details")) {
    let count = 0;
    for (const row of section.querySelectorAll(".row-link")) {
      const id = row.dataset.demo;
      if (!id || !query) {
        row.hidden = false;
        count++;
        continue;
      }
      const cell = WORKCELLS[id];
      const terms = [id, cell?.label, cell?.note, devices[id]?.[0], DEMOS[id]?.label, DEMOS[cellDemoFor[id]?.id]?.label,
        cellDemoFor[id] && "交互运行", row.textContent, ...(recordingsFor[id] || []).map(key => publicReplays.get(key)?.textContent)];
      row.hidden = !terms.filter(Boolean).some(text =>
        text.toLowerCase().includes(needle) || english(text).toLowerCase().includes(needle));
      if (!row.hidden) count++;
    }
    section.querySelector(".count").textContent = String(count);
    section.hidden = !count;
    if (query) section.open = true;
    else if (section.dataset.beforeSearch) {
      section.open = section.dataset.beforeSearch === "open";
      delete section.dataset.beforeSearch;
    }
    total += count;
  }
  byId("lab-empty").hidden = total > 0;
  list.classList.toggle("group", Boolean(query));
  if (route) renderCard();
}

function setQuery(text) {
  if (!query && text.trim()) {
    for (const section of byId("lab-list").querySelectorAll("details")) {
      section.dataset.beforeSearch = section.open ? "open" : "closed";
    }
  }
  query = text.trim();
  if (!query) revealed = null;
  byId("scroll").scrollTop = 0;
  byId("query").value = text;
  byId("query-clear").hidden = !text;
  byId("lab-list").classList.toggle("finding", Boolean(query));
  renderInstrumentList();
}

let catalogueRequest = null;
function loadCatalogue() {
  catalogueRequest ||= fetchJson("/api/instruments").then((items) => {
    // The library and overview share one list. World views and legacy detail
    // links still need all assets, including assemblies listed under Workcells.
    catalogue = items.filter(item => roleOf(item.id) !== "产线");
    renderInstrumentList();
    return items;
  }, (error) => {
    catalogueRequest = null;
    throw error;
  });
  return catalogueRequest;
}

// ---------------------------------------------------------------- instrument overview

function clearOverview() {
  overviewInput = pointerOrigin = null;
  if (locatedRow) locatedRow.removeAttribute("data-located");
  locatedRow = null;
  for (const id of ["overview-tools", "overview-labels", "overview-name", "overview-detail"]) byId(id).hidden = true;
  byId("overview-labels").replaceChildren();
  syncStageFooter();
  const canvas = byId("scene");
  for (const key of ["overviewTotal", "overviewReady", "overviewFailed", "overviewSelected"]) delete canvas.dataset[key];
}

function overviewGroups() {
  return roles.map(([label]) => ({ label, instruments: catalogue.filter(({ id }) => roleOf(id) === label)
    .map(({ id, label: fallback, view }) => ({ id, name: instrumentName(id, fallback), view })) }))
    .filter(({ instruments }) => instruments.length);
}

// The catalogue layout includes the three standalone lines. The generator
// stores a pair of framing regions (models and label) for each block.
function instrumentLayout(layout) {
  const { camera } = layout;
  const regions = [];
  const blocks = layout.blocks.filter((block, i) => {
    if (block.category === "产线") return false;
    regions.push(...camera.frame_regions_m.slice(2 * i, 2 * i + 2));
    return true;
  });
  const [x, y, z] = [3, 4, 5].map(axis => Math.max(...regions.map(box => box[axis])));
  return {
    ...layout, blocks, extent_m: [0, 0, x, z],
    camera: { ...camera, frame_regions_m: regions, frame_bounds_m: [0, 0, 0, x, y, z] },
  };
}

function overviewProgress(overview) {
  const entries = [...overview.entries.values()];
  const count = (status) => entries.filter((entry) => entry.status === status).length;
  const ready = count("ready"), failed = count("failed"), missing = count("missing");
  const canvas = byId("scene");
  canvas.dataset.overviewTotal = String(entries.length);
  canvas.dataset.overviewReady = String(ready);
  canvas.dataset.overviewFailed = String(failed);
  const status = byId("overview-progress");
  const total = entries.length;
  if (ready + failed + missing < total) {
    setText(status, `正在加载 3D 模型（${ready}/${total}）…`, `Loading 3D models (${ready}/${total})…`);
  } else {
    setText(status, `${total} 台仪器 · ${ready} 台有 3D 模型${failed ? ` · ${failed} 台加载失败` : ""}`,
      `${total} instruments · ${ready} with 3D models${failed ? ` · ${failed} failed to load` : ""}`);
  }
}

// Labels must fit the same projected gutter at every zoom level.
const shortZoneNames = {
  自动移液工作站: "Automation", 液体处理: "Liquids", 理化分析: "Analysis",
  合成与纯化: "Synthesis", "DNA 链": "DNA", 导轨穿梭站: "Rail shuttle",
  平面磁浮台: "Planar maglev",
};
function updateOverviewLabels(overview, labels) {
  // Single layout read per frame, followed by pure DOM writes to avoid forced synchronous reflow loops.
  const viewport = scene.overviewViewport();
  const labelRoot = byId("overview-labels");
  const zoneUpdates = [];
  for (const zone of overview.zones) {
    let node = labels.get(zone);
    if (!node) {
      node = element("span", undefined, "overview-zone");
      setText(node, zone.label, shortZoneNames[zone.label] || english(zone.label));
      if (zone.note) {
        node.classList.add("overview-zone--line");
        const note = element("span", zone.note, "overview-zone-note");
        note.style.fontSize = `${overview.labelNoteScale}em`;
        node.append(note);
      }
      labelRoot.append(node);
      labels.set(zone, node);
    }
    const pixel = scene.projectOverview(zone.point, undefined, viewport);
    const fontPx = pixel ? overview.labelFont(zone, scene.camera, viewport.height) : 0;
    zoneUpdates.push([node, pixel, fontPx]);
  }
  const placeholderUpdates = [];
  for (const entry of overview.entries.values()) {
    if (entry.status !== "failed" && entry.status !== "missing") continue;
    let caption = labels.get(entry);
    if (!caption) {
      caption = element("span", entry.name, "overview-placeholder");
      setLabel(caption, "title", entry.status === "failed" ? "模型加载失败" : "暂无 GLB 模型");
      labelRoot.append(caption);
      labels.set(entry, caption);
    }
    const pixel = entry === overview.selected ? null : scene.projectOverview(entry.caption, undefined, viewport);
    placeholderUpdates.push([caption, pixel]);
  }
  const name = byId("overview-name");
  const entry = overview.selected;
  const namePixel = entry ? scene.projectOverview(entry.anchor, entry.bounds, viewport) : null;

  for (const [node, pixel, fontPx] of zoneUpdates) {
    node.hidden = !pixel;
    if (!pixel) continue;
    node.style.fontSize = `${fontPx}px`;
    node.style.maxWidth = "none";
    node.style.transform = `translate(${pixel.x}px, ${pixel.y}px) translate(-50%, -50%)`;
  }
  for (const [caption, pixel] of placeholderUpdates) {
    caption.hidden = !pixel;
    if (pixel) caption.style.transform = `translate(${pixel.x}px, ${pixel.y}px) translate(-50%, 0)`;
  }
  const next = entry?.name || "";
  setText(name, next);
  name.hidden = !namePixel;
  if (namePixel) name.style.transform = `translate(${namePixel.x}px, ${namePixel.y}px) translate(-50%, -100%)`;
}

async function openOverview(g) {
  byId("overview-tools").hidden = byId("overview-labels").hidden = false;
  setText(byId("overview-progress"), "读取仪器目录…");
  syncStageFooter();
  setLabel(byId("scene"), "aria-label", "仪器总览 3D 场景。拖动旋转，右键或双指拖动平移，滚轮或双指缩放");
  try {
    await loadCatalogue();
    if (g !== gen) return;
    if (!scene) {
      setText(byId("overview-progress"), `${overviewGroups().flatMap(group => group.instruments).length} 台仪器 · 可通过列表打开详情`);
      return;
    }
    viewNotice();
    const labels = new Map();
    const layout = instrumentLayout(await loadOverviewLayout());
    if (g !== gen) return;
    await scene.showOverview({ groups: overviewGroups(), layout }, overviewProgress,
      (overview) => updateOverviewLabels(overview, labels));
    const row = document.activeElement?.closest("#instrument-list [data-instrument]");
    if (g === gen && row) selectOverview(row.dataset.instrument, "keyboard", true);
  } catch (error) {
    if (g !== gen) return;
    setText(byId("overview-progress"), "无法显示仪器总览");
    viewNotice(error.message);
  }
}

function selectOverview(id, input, locate = false) {
  if (staged?.view !== "overview" || !scene?.overview) return;
  if (!locate && (id || null) === (scene.overview.selected?.id || null) && (!id || overviewInput === input)) return;
  const entry = scene.selectOverview(id, locate);
  overviewInput = entry ? input : null;
  const detail = byId("overview-detail");
  detail.hidden = input !== "touch" || !entry;
  if (entry && input === "touch") detail.href = routeUrl({ view: "instrument", id: entry.id });
  const canvas = byId("scene");
  if (entry) canvas.dataset.overviewSelected = entry.id;
  else delete canvas.dataset.overviewSelected;
  if (locatedRow) locatedRow.removeAttribute("data-located");
  locatedRow = entry && byId("instrument-list").querySelector(`[data-instrument="${CSS.escape(entry.id)}"]`);
  if (locatedRow) locatedRow.dataset.located = "";
}

const overviewCanvas = byId("scene");
overviewCanvas.addEventListener("pointermove", (event) => {
  if (pointerOrigin) {
    if (Math.hypot(event.clientX - pointerOrigin.x, event.clientY - pointerOrigin.y) > 6) pointerOrigin.dragged = true;
    return;
  }
  if (event.pointerType === "mouse" && !event.buttons && staged?.view === "overview") {
    selectOverview(scene?.pickOverview(event.clientX, event.clientY)?.id, "mouse");
  }
});
overviewCanvas.addEventListener("pointerleave", () => {
  if (overviewInput === "mouse") selectOverview(null);
});
overviewCanvas.addEventListener("pointerdown", (event) => {
  if (staged?.view !== "overview") return;
  if (!event.isPrimary) {
    if (pointerOrigin) pointerOrigin.dragged = true;
    return;
  }
  if (event.button !== 0) return;
  pointerOrigin = { x: event.clientX, y: event.clientY };
  selectOverview(null);
});
overviewCanvas.addEventListener("wheel", () => {
  if (overviewInput === "mouse") selectOverview(null);
});
overviewCanvas.addEventListener("pointercancel", () => { pointerOrigin = null; });
overviewCanvas.addEventListener("pointerup", (event) => {
  if (!event.isPrimary || !pointerOrigin) return;
  const { dragged } = pointerOrigin;
  pointerOrigin = null;
  if (dragged || staged?.view !== "overview") return;
  const entry = scene?.pickOverview(event.clientX, event.clientY);
  if (event.pointerType === "mouse" && entry) navigate({ view: "instrument", id: entry.id });
  else selectOverview(entry?.id, "touch");
});
byId("overview-home").addEventListener("click", () => {
  selectOverview(null);
  scene?.resetView();
});
byId("instrument-list").addEventListener("focusin", (event) => {
  const row = event.target.closest("[data-instrument]");
  if (row?.matches(":focus-visible")) selectOverview(row.dataset.instrument, "keyboard", true);
});
byId("instrument-list").addEventListener("focusout", (event) => {
  if (overviewInput === "keyboard" && !event.relatedTarget?.closest("#instrument-list")) selectOverview(null);
});
addEventListener("keydown", (event) => {
  if (event.key === "Escape" && staged?.view === "overview") selectOverview(null);
});

// ---------------------------------------------------------------- instrument area

const loopMotionPreference = matchMedia("(prefers-reduced-motion: reduce)");
const loopPreviewLabel = () => loopMotionPreference.matches ? "静态预览（已减少动效）" : "循环动画";
loopMotionPreference.addEventListener?.("change", () => {
  const chip = byId("sel-chips").querySelector("[data-loop-preview]");
  if (chip) setText(chip, loopPreviewLabel());
});

function maglevPlateLegend(parts) {
  const list = element("ul");
  list.setAttribute("role", "list");
  for (const [part, label] of [
    ["plate_assay", "吸光度测定样品"],
    ["plate_imaging", "成像样品"],
    ["plate_reagent", "试剂板"],
  ]) {
    const color = parts[part]?.procedural?.color;
    if (!color) return null;
    const item = element("li");
    const swatch = element("span", undefined, "plate-swatch");
    swatch.style.backgroundColor = color;
    swatch.setAttribute("aria-hidden", "true");
    item.append(swatch, textNode(label));
    list.append(item);
  }
  const legend = element("div", undefined, "plate-legend");
  legend.append(element("span", "板色"), list);
  return legend;
}

async function openInstrument(g, id) {
  let assets;
  try {
    assets = await loadCatalogue();
  } catch (error) {
    if (g === gen) showError(error);
    return;
  }
  if (g !== gen) return;
  const item = assets.find((entry) => entry.id === id);
  if (!item) {
    navigate({ ...firstItem("instrument"), fallbackNotice: `未找到仪器「${id}」，已切换至默认仪器。` }, { replace: true });
    return;
  }
  const previews = item.view.detail_previews || [];
  const selected = previews.find(preview => preview.id === staged.preview) || previews[0];
  const view = selected?.view || item.view;
  const previewDetails = selected?.display_details;
  const choices = byId("model-previews");
  choices.replaceChildren(...previews.map((preview, index) => {
    const link = element("a", preview.label, "gh");
    link.href = routeUrl({ view: "instrument", id, preview: index ? preview.id : undefined });
    link.dataset.route = "";
    if (preview === selected) link.setAttribute("aria-current", "page");
    return link;
  }));
  choices.hidden = previews.length === 0;
  instrument = selected ? { ...item, view } : item;
  renderCard();
  const assembly = Boolean(view.assembly);
  const inspectionClip = item.id === "incubated_shaker";
  const name = instrumentDisplayName(item);
  setText(byId("model-title"), name);
  const subtitle = [view.display_name, devices[item.id]?.[2]].filter(Boolean);
  setText(byId("model-id"), distinctDisplayName(name, subtitle.join(" · ")),
    distinctDisplayName(english(name), subtitle.map(english).join(" · ")));
  const display = panelDisplay(item);
  const behaviour = previewDetails?.behaviour_label || (behaviourTone[item.implementation]
    ? "行为已实现"
    : display ? "目录预览" : implementationLabels[item.implementation] || item.implementation);
  const loop = assembly && view.playback === "loop";
  const preview = pill("preview", loop ? loopPreviewLabel() : assembly || inspectionClip || view.inspection ? "部件预览"
    : view.model ? "静态预览" : "无 3D 模型");
  if (loop) preview.dataset.loopPreview = "";
  byId("sel-chips").replaceChildren(
    pill(behaviourTone[item.implementation] || "preview", behaviour),
    preview,
    ...(display?.coverage_badge ? [pill("preview", display.coverage_badge)] : []),
    ...(view.pipette ? [pill("preview", pipetteLabel(view.pipette))] : []),
  );
  setText(byId("detail-title"), "规格");
  const target = demoFor[item.id];
  const action = byId("instrument-action");
  action.hidden = !target;
  if (target) {
    action.href = routeUrl(target);
    setText(action, "交互运行");
  }
  const specifications = previewDetails?.specifications ?? item.specifications ?? {};
  const specs = Object.entries(specifications).filter(([key]) => specLabels[key])
    .map(([key, value]) => formatSpecRow(item.id, key, value));
  const fidelitySource = (previewDetails && view.source_url) || item.fidelity?.source;
  const manual = element("a", "打开厂商资料");
  if (fidelitySource?.startsWith("https://")) {
    manual.href = fidelitySource;
    manual.target = "_blank";
    manual.rel = "noopener noreferrer";
  }
  // An assembly's module and instance counts are known once the manifest has loaded.
  const modelFact = element("span", "装配清单");
  const summary = summaryRow(item);
  const fidelityNote = previewDetails?.fidelity_note || display?.fidelity_note || item.fidelity?.note;
  const noteSummary = !previewDetails?.fidelity_note && !display?.fidelity_note && Object.hasOwn(instrumentNotes, item.id)
    ? instrumentNotes[item.id] : null;
  rows(byId("properties"), [
    ...(view.pipette ? [["移液头", pipetteLabel(view.pipette)]] : []),
    ...(summary ? [summary] : []),
    ...(display?.cli_modes ? [["CLI 模式登记", display.cli_modes, { prose: true }]] : []),
    ...(display?.runtime_coverage ? [["实跑覆盖范围", display.runtime_coverage, { prose: true }]] : []),
    ["行为状态", previewDetails?.behaviour_label || display?.catalog_status
      || implementationLabels[item.implementation] || item.implementation,
      display?.catalog_status ? { prose: true } : undefined],
    ["状态机", item.states.join(" / ") || "无"],
    ...specs,
    ...(fidelityNote ? [
      ["型号依据与仿真假设", fidelityNote, {
        prose: true,
        en: noteSummary || english(fidelityNote), original: Boolean(noteSummary),
      }],
      ...(fidelitySource ? [["厂商资料", manual.href ? manual : fidelitySource]] : []),
    ] : []),
    ["模型", assembly ? modelFact : view.model ? "GLB 2.0" : "暂无 3D 模型"],
  ]);
  const emptyCommands = display?.empty_commands_note || "无";
  byId("instrument-commands").replaceChildren(...(item.commands.length ? item.commands : [emptyCommands]).map((text) => element("li", text)));
  byId("instrument-faults").replaceChildren(...(item.faults.length ? item.faults : ["无"]).map((text) => element("li", text)));
  byId("command-count").textContent = String(item.commands.length);
  byId("fault-count").textContent = String(item.faults.length);
  byId("instrument-details").hidden = false;
  showManual(g, item);
  setCredit(view.model || assembly ? view : null);
  if (!view.model && !assembly) {
    viewNotice("该仪器暂无 3D 模型，规格和命令见右侧卡片。");
    return;
  }
  if (!assembly) {
    byId("download").href = view.model;
    byId("download").hidden = false;
  }
  setLabel(byId("scene"), "aria-label", `${name}的 3D 模型。拖动旋转，右键或双指拖动平移，滚轮或双指缩放`,
    `${english(name)}. ${english("3D 模型。拖动旋转，右键或双指拖动平移，滚轮或双指缩放")}`);
  if (!scene) return;
  viewNotice("正在加载 3D 模型…");
  try {
    const result = await (inspectionClip ? scene.showAssembly(view, {
      build: buildKs4000Inspection, onClipFrame: renderInspectionClip, fitMargin: .8,
    }) : assembly ? scene.showAssembly(view) : scene.show(view, { assetId: item.id }));
    if (!result || g !== gen) return; // superseded by a later switch
    scene.setState(null, { immediate: true });
    byId("scene").dataset.model = item.id;
    viewNotice();
    viewWarning(result.missing);
    if (result.missing.length) byId("sel-chips").append(pill("warning", `缺少 ${result.missing.length} 个绑定部件`));
    if (inspectionClip && result.missing.length === 0) {
      renderInspectionClip(0, false, scene.assembly.period);
      byId("inspection-controls").hidden = byId("inspection-play-icon").hidden = false;
      updateInsets();
    }
    if (assembly) {
      const { parts, instances } = scene.assembly.manifest;
      const count = Object.keys(parts).length;
      setText(modelFact, `装配清单（${count} 个模块 · ${instances.length} 个实例）`,
        `${count} modules · ${instances.length} instances`);
      if (item.id === "maglev_line") {
        const legend = maglevPlateLegend(parts);
        if (legend) byId("sel-chips").append(legend);
      }
    }
    const inspectable = (assembly ? scene.assembly.kind === "stages" : Boolean(view.inspection))
      && scene.inspection.some(part => !part.secondary);
    const secondary = scene.inspection.some(part => part.secondary);
    byId("inspect-block").hidden = byId("inspect-toggle").hidden = !inspectable;
    byId("inspect-row-secondary").hidden = byId("inspect-toggle-secondary").hidden = !secondary;
    setInspectionOpen(false, { apply: false });
    setInspectionOpen(false, { apply: false, secondary: true });
  } catch (error) {
    if (g === gen) viewNotice(`3D 模型加载失败：${error.message}`, `3D model failed to load. ${english(error.message)}`);
  }
}

function renderInspectionClip(seconds, playing, duration) {
  const label = playing ? "暂停" : seconds >= duration ? "再次播放" : seconds > 0 ? "继续播放" : "播放装卸与振荡";
  const play = byId("inspection-play");
  setText(play, label);
  const icon = byId("inspection-play-icon");
  if (icon.title !== localize(label)) {
    setLabel(icon, "title", label);
    setLabel(icon, "aria-label", label);
    icon.dataset.icon = playing ? "pause" : "play";
  }
  byId("inspection-restart").disabled = !playing && seconds === 0;
  const phase = byId("inspection-phase");
  const phaseLabel = ks4000InspectionPhase(seconds);
  setText(phase, phaseLabel);
}

// The agent-visible instrument manual (analytical QC instruments), generated by analytical_station.manual_text.
async function showManual(g, item) {
  const block = byId("instrument-manual");
  block.hidden = true;
  block.open = false;
  byId("manual-text").textContent = "";
  if (!item.manual) return;
  try {
    const manual = await fetchJson(`/api/manual/${encodeURIComponent(item.id)}`);
    if (g !== gen) return;
    byId("manual-text").textContent = manual.text;
    block.hidden = false;
  } catch (error) {
    if (g === gen) showError(error);
  }
}

// ---------------------------------------------------------------- unified world live area

async function fetchWorldJson(url, { method = "GET", body, signal } = {}) {
  const options = { method, cache: "no-store", signal };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(url, options);
  if (!response.ok) {
    const parsed = await response.json().catch(() => ({}));
    const err = new Error(parsed.error || `本地仿真服务返回 ${response.status}`);
    err.status = response.status;
    err.errorId = parsed.error_id || null;
    throw err;
  }
  return response.json();
}

function renderWorldList(viewState) {
  const list = ensureWorldList();
  const worlds = viewState?.worlds || [];
  const activeKey = viewState?.worldKey || staged?.id || null;
  const blocks = [];

  const worldBlock = element("div");
  const caption = element("p", undefined, "caption");
  caption.append(element("span", "统一世界"), element("span", String(worlds.length), "count"));
  worldBlock.append(caption);
  if (worlds.length) {
    const group = element("div", undefined, "group");
    for (const key of worlds) {
      const link = element("a", undefined, "row-link");
      link.href = routeUrl({ view: "world", id: key });
      link.dataset.route = "";
      link.dataset.world = key;
      if (activeKey && key === activeKey) link.setAttribute("aria-current", "page");
      const txt = element("span", undefined, "txt");
      txt.append(element("b", key), element("small", "公开快照投影 · /api/world/state"));
      link.append(txt);
      group.append(link);
    }
    worldBlock.append(group);
  } else {
    worldBlock.append(element("p", "当前服务未注册统一世界会话，仅支持显式接入的公开世界来源。", "hint"));
  }
  blocks.push(worldBlock);

  const navBlock = element("div");
  const navCaption = element("p", undefined, "caption");
  navCaption.append(element("span", "返回"));
  const navGroup = element("div", undefined, "group");
  const backLink = element("a", undefined, "row-link");
  backLink.href = routeUrl({ view: "demo", id: "reader" });
  backLink.dataset.route = "";
  const backTxt = element("span", undefined, "txt");
  backTxt.append(element("b", "默认演示 · 读板与恢复"), element("small", "退出统一世界并回到既有演示"));
  backLink.append(backTxt);
  navGroup.append(backLink);
  navBlock.append(navCaption, navGroup);
  blocks.push(navBlock);

  list.replaceChildren(...blocks);

  const switcher = byId("model-previews");
  setLabel(switcher, "aria-label", "切换统一世界");
  if (worlds.length > 1) {
    switcher.replaceChildren(...worlds.map((key) => {
      const link = element("a", key, "gh");
      link.href = routeUrl({ view: "world", id: key });
      link.dataset.route = "";
      if (activeKey && key === activeKey) link.setAttribute("aria-current", "page");
      return link;
    }));
    switcher.hidden = false;
  } else {
    switcher.replaceChildren();
    switcher.hidden = true;
  }
}

function renderWorldDeviceStrip(layout) {
  const strip = byId("device-strip");
  const entries = layout?.devices ? Object.entries(layout.devices) : [];
  if (!entries.length) {
    strip.replaceChildren();
    strip.hidden = true;
    updateInsets();
    return;
  }
  setLabel(strip, "aria-label", "统一世界设备，点击查看近景");
  strip.replaceChildren(...entries.map(([id, device]) => {
    const chip = element("button");
    chip.dataset.device = id;
    setLabel(chip, "title", [device.view?.display_name, "点击查看近景，再点一次回到全景"].filter(Boolean).join(" · "));
    chip.append(element("span", "", "device-live"), textNode(instrumentName(device.asset, id)));
    chip.type = "button";
    chip.setAttribute("aria-pressed", String(scene?.focusedDevice === id));
    chip.addEventListener("click", () => focusDevice(id, device, chip));
    return chip;
  }));
  strip.hidden = false;
  updateInsets();
}

function renderWorldControls(viewState) {
  const ready = Boolean(viewState?.envelope);
  const isBusy = Boolean(viewState?.busy);
  const isPolling = Boolean(viewState?.polling);
  byId("demo-controls").hidden = false;
  setLabel(byId("demo-controls"), "aria-label", "统一世界实况控制");
  setText(byId("reset"), "重置");
  setText(byId("step"), "刷新");
  byId("reset").disabled = isBusy && !ready;
  byId("step").disabled = isBusy;
  byId("play").disabled = !ready || (isBusy && !isPolling);
  setText(byId("play-label"), isPolling ? "暂停刷新" : "自动刷新");
  byId("play").dataset.icon = isPolling ? "pause" : "play";
}

function renderWorldView(viewState) {
  if (staged?.view !== "world") return;
  renderWorldList(viewState);
  renderCard();
  renderWorldControls(viewState);

  const fallbackBtn = byId("instrument-action");
  if (viewState.error) {
    fallbackBtn.hidden = false;
    fallbackBtn.href = routeUrl(viewState.error.fallbackRoute || { view: "demo", id: "reader" });
    setText(fallbackBtn, "返回默认演示");
    return;
  }
  fallbackBtn.hidden = true;

  if (!viewState.envelope) {
    setText(byId("model-title"), viewState.worldKey ? `统一世界 · ${viewState.worldKey}` : "统一世界");
    setText(byId("model-id"), "正在读取 /api/world/state 公开快照…");
    setText(byId("detail-title"), "统一世界公开状态");
    setBadge(byId("model-state"), "idle", "加载中");
    if (scene) viewNotice("正在读取统一世界公开快照…");
    return;
  }

  const { envelope, preparedLayout, summary, missing, polling } = viewState;
  const noticeNode = byId("notice");
  noticeNode.hidden = true;
  delete noticeNode.dataset.routeNotice;
  setText(byId("model-title"), viewState.worldKey ? `统一世界 · ${viewState.worldKey}` : (envelope.world_id || "统一世界"));
  setText(byId("model-id"), [envelope.world_id, envelope.layout_id].filter(Boolean).join(" · "));
  setText(byId("detail-title"), "统一世界公开状态");
  byId("clock").textContent = summary.timeText;

  if (summary.occupiedUnmappedSlots.length) {
    setBadge(byId("model-state"), "warning", "含未映射槽位");
  } else if (polling) {
    setBadge(byId("model-state"), "running", "轮询中");
  } else {
    setBadge(byId("model-state"), "ok", "已连接");
  }

  const chips = [
    pill("preview", "公开快照"),
    pill(summary.confirmedCarriers.length ? "ok" : "preview", `已确认载具 ${summary.confirmedCarriers.length}`),
  ];
  if (summary.occupiedUnmappedSlots.length) {
    chips.push(pill("warning", summary.unmappedWarningText));
  }
  byId("sel-chips").replaceChildren(...chips);

  rows(byId("properties"), summary.propertyRows);

  const locationNode = byId("plate-location");
  locationNode.hidden = !summary.carrierChipText;
  setText(locationNode, summary.carrierChipText);

  const warningNode = byId("view-warning");
  const warningParts = [];
  const titleParts = [];
  if (missing?.length) {
    warningParts.push(`模型缺少 ${missing.length} 个绑定部件`);
    titleParts.push(`GLB 中找不到：${missing.join("、")}`);
  }
  if (summary.occupiedUnmappedSlots.length) {
    warningParts.push(summary.unmappedWarningText);
    titleParts.push(summary.unmappedWarningTitle);
  }
  warningNode.hidden = !warningParts.length;
  setText(warningNode, warningParts.join(" · "));
  setLabel(warningNode, "title", titleParts.join("；"));

  renderWorldDeviceStrip(preparedLayout);
  byId("scene").dataset.model = `world:${viewState.worldKey || envelope.world_id || "active"}`;
  setLabel(byId("scene"), "aria-label", "统一世界 3D 舞台。拖动旋转，右键或双指拖动平移，滚轮或双指缩放");
  viewNotice(sceneError || "");
  updateInsets();
}

function renderWorldError(errInfo) {
  if (staged?.view !== "world") return;
  showError({ message: errInfo.message });
  setBadge(byId("model-state"), "faulted", "读取失败");
  setText(byId("model-title"), errInfo.requestedWorldKey ? `统一世界 · ${errInfo.requestedWorldKey}` : "统一世界");
  setText(byId("model-id"), "读取失败，已清理舞台载具");
  byId("clock").textContent = "-";
  byId("plate-location").hidden = true;
  byId("plate-location").textContent = "";
  byId("view-warning").hidden = true;
  byId("view-warning").textContent = "";
  byId("sel-chips").replaceChildren(pill("faulted", errInfo.errorId || (errInfo.status ? `HTTP ${errInfo.status}` : "读取失败")));
  rows(byId("properties"), [
    ["状态", "读取失败，已清理旧世界载具并停止渲染。"],
    ["恢复方式", "可点击下方「返回默认演示」，或在左侧切换其他已注册世界。"],
  ]);
  renderWorldDeviceStrip(null);
  delete byId("scene").dataset.model;
  viewNotice(errInfo.message);
  const fallbackBtn = byId("instrument-action");
  fallbackBtn.hidden = false;
  fallbackBtn.href = routeUrl(errInfo.fallbackRoute || { view: "demo", id: "reader" });
  setText(fallbackBtn, "返回默认演示");
  updateInsets();
}

async function openWorld(g, next) {
  if (!worldController || g !== gen) return;
  await worldController.open({ worldKey: next.id || null });
}

// ---------------------------------------------------------------- demo area

function setDemoFlags(next) {
  demo = next.id;
  proteinPipeline = demo === "protein-pipeline";
  flexDemo = demo === "flex";
  pipeline = demo === "pipeline" || proteinPipeline || flexDemo;
  protein = demo === "protein";
  proteinId = next.device || "protein_sec";
  flexAsset = next.device || "liquid_handler_8ch";
  proteinPolicy = next.policy || "fixed";
  endpoint = flexDemo ? `/api/flex/${flexAsset}`
    : protein ? `/api/protein/${proteinId}`
    : proteinPipeline ? `/api/protein-pipeline/${proteinPolicy}`
    : pipeline ? "/api/pipeline" : "/api";
}

async function openDemo(g, next) {
  setDemoFlags(next);
  setText(byId("model-title"), DEMOS[demo].label);
  if (demo === DNA_RAIL_AUTOMATION_ID) {
    await openDnaRailAutomation(g);
    return;
  }
  byId("demo-events").hidden = false;
  byId("measurements").hidden = flexDemo;
  updateInsets();
  setText(byId("detail-title"), flexDemo ? "移液状态" : pipeline ? "流水线状态" : "仪器状态");
  byId("protein-pipeline-case").hidden = !proteinPipeline;
  for (const button of document.querySelectorAll("[data-policy]")) button.setAttribute("aria-pressed", String(button.dataset.policy === proteinPolicy));
  renderControls();
  if (!await request("state")) {
    if (g === gen) viewNotice("演示没有启动，原因见右侧卡片。");
    return;
  }
  if (pipeline) await showWorkcell(g);
  else await showDemoInstrument(g);
}

function dnaRailAutomationReady() {
  return demo === DNA_RAIL_AUTOMATION_ID && byId("scene").dataset.model === DNA_RAIL_AUTOMATION_ID;
}

async function openDnaRailAutomation(g) {
  setText(byId("model-id"), "12 工位自动化布局（按 1:1 图纸）");
  setText(byId("detail-title"), "长轨自动转运");
  const framing = element("select");
  setLabel(framing, "aria-label", "选择取景位置");
  framing.id = "rail-auto-framing";
  const stations = [
    ["overview", "全景"],
    ["top", "俯视（对齐图纸）"],
    ["deck", "九板平台"],
    ["opentrons_flex", "Opentrons Flex"],
    ["agilent_5400", "Agilent 5400"],
    ["clariostar_plus", "CLARIOstar Plus"],
    ["biorad_cfxopus", "Bio-Rad CFX Opus 96"],
    ["plate_peeler", "XPeel 撕膜机"],
    ["azenta_a4s", "Azenta a4S 封膜机"],
    ["bench_shaker_2x2", "2×2 BioShake 振荡台"],
    ["reagent_dispenser", "Reagent Dispenser"],
    ["liconic_stx44", "LiCONiC StoreX STX44"],
  ];
  for (const [id, label] of stations) {
    const option = new Option("", id);
    setText(option, label);
    framing.add(option);
  }
  framing.addEventListener("change", () => {
    const id = framing.value;
    if (id === "overview") return scene.resetView();
    if (!scene?.assembly) return;
    const bounds = new Box3();
    if (id === "bench_shaker_2x2") {
      // The four shakers are separate instances of one model.
      for (const name of ["plate_shaker_f1", "plate_shaker_f2", "plate_shaker_r1", "plate_shaker_r2"]) {
        const shaker = scene.assembly.instances.get(name);
        if (shaker) bounds.expandByObject(shaker.group);
      }
    } else {
      const group = id === "top" ? scene.assembly.root : scene.assembly.instances.get(id)?.group;
      if (group) bounds.setFromObject(group);
    }
    if (bounds.isEmpty()) return;
    const center = bounds.getCenter(new Vector3());
    scene.controls.target.copy(center);
    const direction = id === "top" ? new Vector3(0, 1, .001)
      : id === "deck" ? new Vector3(.1, 1.7, .85) : new Vector3(.3, .7, 1.6);
    scene.fit(bounds, center, direction, id === "top" ? .94 : .83);
    scene.controls.update();
    scene.drawSoon();
  });
  const period = element("span", "PF400 加长臂（Z1160）沿 4.33 m 导轨覆盖全部 12 工位与 9 板小车。");
  rows(byId("properties"), [
    ["全站循环", period, { prose: true }],
    ["北排（-Z，从左到右）", "Opentrons Flex、Agilent 5400、CLARIOstar Plus、Bio-Rad CFX Opus、XPeel 撕膜机"],
    ["南排（+Z，从左到右）", "Azenta a4S、2×2 BioShake 3000 elm（同桌四台）、Reagent Dispenser、LiCONiC StoreX STX44"],
    ["取景", framing],
  ]);
  setCredit(DNA_RAIL_AUTOMATION_VIEW);
  if (!scene) {
    setBadge(byId("model-state"), "faulted", "无法显示");
    return;
  }
  viewNotice("正在加载 12 工位 DNA 自动化长轨…");
  try {
    const result = await scene.showAssembly(DNA_RAIL_AUTOMATION_VIEW, {
      fitMargin: .92,
      onClipFrame: () => {
        if (g !== gen) return;
        renderDnaRailAutomation();
      },
    });
    if (!result || g !== gen) return;
    viewWarning(result.missing);
    if (result.missing.length) throw new Error("缺少机械部件绑定");
    byId("scene").dataset.model = DNA_RAIL_AUTOMATION_ID;
    const seconds = scene.assembly.period.toFixed(1);
    period.prepend(textNode(`每轮 ${seconds} s。`, `${seconds} s per cycle. `));
    viewNotice();
    renderDnaRailAutomation();
  } catch (error) {
    if (g !== gen) return;
    viewNotice(`12 工位长轨加载失败：${error.message}`);
    setBadge(byId("model-state"), "faulted", "加载失败");
  }
}

function renderDnaRailAutomation() {
  const ready = dnaRailAutomationReady();
  const seconds = ready ? scene.playbackSeconds() : 0;
  const running = ready && scene.continuous;
  const done = ready && seconds >= scene.assembly.period;
  byId("step").disabled = !ready || running || done;
  byId("reset").disabled = !ready || (!running && seconds === 0);
  byId("play").disabled = !ready;
  setText(byId("play-label"), running ? "暂停" : done ? "重播长轨演示" : seconds > 0 ? "继续播放" : "播放长轨演示");
  byId("play").dataset.icon = running ? "pause" : "play";
  if (!ready) return;

  const [state, label] = running ? ["running", "转运中"] : done ? ["done", "已复位"]
    : seconds > 0 ? ["paused", "已暂停"] : ["idle", "就绪"];
  const badge = byId("model-state");
  if (badge.textContent !== localize(label)) setBadge(badge, state, label);
  byId("clock").textContent = `${seconds.toFixed(1)} s`;
  const location = byId("plate-location");
  const parent = scene.assembly.manifest.holds.findLast(({ t }) => t <= seconds)?.instance;
  const labelByParent = {
    seat_car: "小车 B1 板位",
    arm: "PF400 加长臂夹爪",
    plate_peeler: "XPeel 撕膜机",
    reagent_dispenser: "Reagent Dispenser",
    biorad_cfxopus: "Bio-Rad CFX Opus",
    clariostar_plus: "CLARIOstar Plus",
    plate_shaker_f1: "BioShake F1（前左）",
    plate_shaker_f2: "BioShake F2（前右）",
    plate_shaker_r1: "BioShake R1（后左）",
    plate_shaker_r2: "BioShake R2（后右）",
    agilent_5400: "Agilent 5400",
    azenta_a4s: "Azenta a4S",
    opentrons_flex: "Opentrons Flex D3",
    liconic_stx44: "LiCONiC StoreX",
  };
  const plateLocation = labelByParent[parent] || labelByParent.seat_car;
  const count = parent === "seat_car" || !parent ? 9 : 8;
  setText(location, `交接板 · ${plateLocation} · 车载 ${count}/9`,
    `Transfer plate · ${english(plateLocation)} · Shuttle ${count}/9`);
  location.hidden = false;
}

// The device chips: the selected demo's own devices. Workcell chips focus a device in the 3D view
// (and carry the live dot of the device executing the step); the protein demo picks its station.
const compactNames = {
  liquid_handler: "Flex", plate_mover: "Plate arm", protein_sec: "SEC", protein_bli: "BLI",
  protein_nanodsf: "nanoDSF", absorbance_reader: "Plate reader",
};
function renderDeviceStrip() {
  const strip = byId("device-strip");
  if (flexDemo) {
    setLabel(strip, "aria-label", "选择 Flex 移液头配置");
    strip.replaceChildren(...Object.entries(flexStations).map(([id, label]) => {
      const chip = element("a", label);
      chip.href = routeUrl({ view: "demo", id: "flex", device: id });
      chip.dataset.route = "";
      if (id === flexAsset) chip.setAttribute("aria-current", "page");
      setLabel(chip, "title", instrumentName(id));
      return chip;
    }));
  } else if (protein) {
    setLabel(strip, "aria-label", "选择表征仪器");
    strip.replaceChildren(...Object.keys(proteinStations).map((id) => {
      const chip = element("a", instrumentName(id));
      chip.href = routeUrl({ view: "demo", id: "protein", device: id });
      chip.dataset.route = "";
      if (id === proteinId) chip.setAttribute("aria-current", "page");
      setLabel(chip, "title", current.assets.find((item) => item.id === id)?.view.display_name || "");
      return chip;
    }));
  } else if (pipeline) {
    setLabel(strip, "aria-label", "工作站设备，点击查看近景");
    strip.replaceChildren(...Object.entries(current.layout.devices).map(([id, device]) => {
      const chip = element("button");
      chip.dataset.device = id;
      setLabel(chip, "title", [device.view.display_name, "点击查看近景，再点一次回到全景"].filter(Boolean).join(" · "));
      const name = instrumentName(device.asset, device.asset);
      chip.append(element("span", "", "device-live"), textNode(name, compactNames[device.asset] || english(name)));
      chip.type = "button";
      chip.setAttribute("aria-pressed", "false");
      chip.addEventListener("click", () => focusDevice(id, device, chip));
      return chip;
    }));
  }
  strip.hidden = !strip.children.length;
  updateInsets();
}

function focusDevice(id, device, chip) {
  const wasFocused = chip.getAttribute("aria-pressed") === "true";
  resetWorkcellView();
  if (wasFocused) return;
  chip.setAttribute("aria-pressed", "true");
  scene?.focusDevice(id);
  if (device.view.source_url) setCredit(device.view);
}

function resetWorkcellView() {
  for (const chip of byId("device-strip").querySelectorAll("button[data-device]")) chip.setAttribute("aria-pressed", "false");
  const framing = byId("rail-auto-framing");
  if (framing) framing.value = "overview";
  if (pipeline) setCredit(flexDemo && current?.layout?.devices?.flex?.view ? current.layout.devices.flex.view : { catalog_id: true });
  scene?.resetView();
}

function syncFineOpsReplay(state, { immediate = false } = {}) {
  if (!scene || typeof extractFineOpsTrajectory !== "function" || typeof attachFineOpsReplay !== "function") {
    return null;
  }
  const trajectory = extractFineOpsTrajectory(state);
  if (!trajectory) {
    scene.clearFineOpsHook?.();
    return null;
  }
  const deviceId = state?.fine_ops_device
    || state?.transfer?.mover
    || undefined;
  return attachFineOpsReplay(scene, trajectory, {
    deviceId,
    autoplay: !immediate && !state?.fine_ops_paused,
    initialTime: state?.fine_ops_time_s ?? undefined,
    platePort: state?.fine_ops_plate_port ?? state?.plate_location ?? undefined,
    lidParkPort: state?.fine_ops_lid_park_port ?? "lid_park",
    followTcp: true,
  });
}

async function showWorkcell(g) {
  renderDeviceStrip();
  const policyLabel = { fixed: "固定脚本", agent: "规则 Agent", review: "规则 Agent · 留样分支" }[proteinPolicy];
  const flexDevice = flexDemo ? current.layout.devices.flex : null;
  setText(byId("model-title"), flexDemo ? `Flex 移液演示 · ${pipetteLabel(flexDevice?.view.pipette)}`
    : proteinPipeline ? "蛋白流水线：SEC、BLI 与 nanoDSF" : DEMOS[demo].label);
  setText(byId("model-id"), flexDemo
    ? (flexDevice?.view.pipette?.model || flexDevice?.view.display_name || "")
    : proteinPipeline ? `标准品经 SEC 分离，馏分送 BLI 测结合，再上 nanoDSF 测热稳定性 · ${policyLabel}`
    : "Flex 配液，PreciseFlex 400 搬板，CLARIOstar Plus 读吸光度");
  setCredit(flexDemo && flexDevice?.view ? flexDevice.view : { catalog_id: true });
  setLabel(byId("scene"), "aria-label", "工作站与样品板的 3D 场景。拖动旋转，右键或双指拖动平移，滚轮或双指缩放");
  scene?.clear({ keepWorkcellView: true });
  renderState();
  if (!scene) return;
  viewNotice("正在加载工作站模型…");
  try {
    const result = await scene.showWorkcell(current.layout);
    if (!result || g !== gen) return;
    scene.setState(current.state, { immediate: true });
    syncFineOpsReplay(current.state, { immediate: true });
    const focused = scene.focusedDevice;
    if (focused) {
      byId("device-strip").querySelector(`button[data-device="${CSS.escape(focused)}"]`)?.setAttribute("aria-pressed", "true");
      const view = current.layout.devices[focused].view;
      if (view.source_url) setCredit(view);
    }
    byId("scene").dataset.model = demo;
    viewNotice();
    viewWarning(result.missing);
  } catch (error) {
    if (g === gen) viewNotice(`3D 模型加载失败：${error.message}`, `3D model failed to load. ${english(error.message)}`);
  }
}

// The reader demo and the protein station demos run one instrument: its model shows the run state.
async function showDemoInstrument(g) {
  const assetId = protein ? current.protein_asset : current.reader_asset;
  const asset = current.assets.find((item) => item.id === assetId);
  renderDeviceStrip();
  const name = instrumentName(asset.id, asset.label);
  if (protein) setText(byId("model-title"), `蛋白表征：${name}`, `Protein characterization · ${english(name)}`);
  else setText(byId("model-title"), DEMOS[demo].label);
  setText(byId("model-id"), protein ? asset.view.display_name : `${name} · ${asset.view.display_name}`);
  setCredit(asset.view);
  byId("download").href = asset.view.model;
  byId("download").hidden = false;
  setLabel(byId("scene"), "aria-label", `${name}的 3D 模型。拖动旋转，右键或双指拖动平移，滚轮或双指缩放`,
    `${english(name)}. ${english("3D 模型。拖动旋转，右键或双指拖动平移，滚轮或双指缩放")}`);
  renderState();
  if (!scene) return;
  viewNotice("正在加载 3D 模型…");
  try {
    const result = await scene.show(asset.view, { assetId: asset.id });
    if (!result || g !== gen) return;
    scene.setState(current.state, { immediate: true });
    syncFineOpsReplay(current.state, { immediate: true });
    byId("scene").dataset.model = asset.id;
    viewNotice();
    viewWarning(result.missing);
  } catch (error) {
    if (g === gen) viewNotice(`3D 模型加载失败：${error.message}`, `3D model failed to load. ${english(error.message)}`);
  }
}

function renderState({ immediate = false } = {}) {
  if (!current) return;
  const { state, jobs, events, wavelengths_nm: wavelengths } = current;
  byId("clock").textContent = `${state.time_s.toFixed(1)} s`;
  renderBadge();
  scene?.setState(state, { immediate });
  syncFineOpsReplay(state, { immediate });
  const job = jobs.at(-1);
  const readings = protein ? proteinProperties(state)
    : proteinPipeline ? proteinPipelineProperties(state) : pipeline ? workcellProperties(state) : [
      ["托盘", state.tray_open ? "已打开" : "已关闭"],
      ["样品板", state.plate_id || "空闲"],
      ["当前作业", state.state === "running" ? `${job.job_id} · ${job.wavelength_nm} nm` : "无"],
      ["可用波长", wavelengths.map((nm) => `${nm} nm`).join(" / ")],
    ];
  rows(byId("properties"), readings);
  byId("event-count").textContent = String(events.length);
  byId("events").replaceChildren(...events.slice().reverse().map((event) => {
    const row = element("li");
    row.dataset.state = eventTone(event);
    const run = jobs.find((item) => item.job_id === event.job_id);
    const route = event.transfer || event;
    const aliquot = event.aliquot;
    const detail = [proteinPipeline && stationLabels[event.active_device], route.carrier && carrierLabels[route.carrier],
      pipeline && route.source ? routeName(route.source, route.target)
      : run && (protein || proteinPipeline ? run.job_id : `${run.wavelength_nm} nm`)]
      .filter(Boolean).join(" · ");
    const aliquotLabel = label => aliquot
      ? `${label(carrierLabels[aliquot.source_carrier])} ${aliquot.source_well} → ${label(carrierLabels[aliquot.target_carrier])} ${aliquot.target_well} · ${aliquot.volume_ul} µL` : "";
    const response = event.decision?.response_nm;
    const decision = event.decision && [event.decision.fraction,
      response === undefined ? null : `${response.toFixed(5)} nm`, event.decision.reason].filter(Boolean).join(" · ");
    const handoff = proteinPipeline && { transfer_started: "开始交接", transfer_completed: "载具就位" }[event.event];
    const eventLabel = handoff || (isReview(event) && "留样复核") || ((protein || proteinPipeline) && proteinEvents[event.event])
      || (flexDemo && flexEvents[event.event]) || eventLabels[event.event] || event.event;
    const summary = label => [label(eventLabel), label(detail), aliquotLabel(label),
      label(decision || event.reason)].filter(Boolean).join(" · ");
    const caption = element("span");
    setText(caption, summary(value => value), summary(english));
    row.append(element("span", "", "event-dot"), caption, element("time", `${event.time_s.toFixed(1)} s`));
    return row;
  }));
  if (protein || proteinPipeline) renderProteinResults();
  else renderResults();
}

function markActiveDevice(active) {
  for (const chip of byId("device-strip").querySelectorAll("[data-device]")) {
    chip.dataset.active = String(chip.dataset.device === active);
  }
}

function proteinPipelineProperties(state) {
  const { carrier_locations: locations, transfer, active_device: active } = state;
  const currentCarrier = byId("plate-location");
  currentCarrier.hidden = !transfer;
  setText(currentCarrier, transfer
    ? `${carrierLabels[transfer.carrier]} · ${routeName(transfer.source, transfer.target)}` : "");
  markActiveDevice(active);
  return [["当前执行", stationLabels[active] || "无"],
    ["F9-C 卡匣托架", state.readers?.sec?.cassette_extended ? "伸出" : "收回"],
    ["RA-I 倾斜工位", state.rai_tilted ? "竖直" : "水平"],
    ...Object.keys(carrierLabels).map((id) => [carrierLabels[id],
      id === transfer?.carrier ? "交接中" : portName(locations[id])])];
}

function proteinProperties(state) {
  const station = proteinStations[proteinId];
  const carrier = byId("plate-location");
  carrier.hidden = !state.plate_id;
  setText(carrier, state.plate_id ? `${station.carrier} · ${state.plate_id}` : "");
  return [
    [station.access, state.tray_open ? "已打开" : "已关闭"],
    [station.carrier, state.plate_id || "未装载"],
    ...(proteinId === "protein_sec" ? [["馏分收集板", state.collector_id || "未装载"]] : []),
    ...(proteinId === "protein_sec" ? [["卡匣托架", state.cassette_extended ? "伸出" : "收回"]] : []),
    ...(proteinId === "protein_nanodsf" ? [["毛细管压盖", state.lid_id || "未安装"]] : []),
    ["当前作业", state.active_job || "无"],
  ];
}

function workcellProperties(state) {
  const { plate_id, plate_location, transfer, readers, active_device } = state;
  const location = transfer ? routeName(transfer.source, transfer.target) : portName(plate_location);
  byId("plate-location").hidden = false;
  setText(byId("plate-location"), `样品板 · ${location}`);
  const device = current.layout.devices[active_device];
  markActiveDevice(active_device);
  const reader = readers && (readers[active_device] || Object.values(readers)[0]);
  const flex = state.panel_flex?.flex;
  const flexHead = pipetteLabel(current.layout.devices.flex?.view.pipette);
  return [
    ["样品板", plate_id], ["板位", location],
    ["当前设备", device?.view.display_name || active_device || "无"],
    ...(flex ? [
      ...(flexHead ? [["移液头", flexHead]] : []),
      ["机头挂枪", `${flex.mounted.length} 支`],
      ["剩余枪头", `${flex.tips_remaining} / ${flex.initial_tips} 支`],
    ] : []),
    ...(reader ? [["读板托盘", reader.tray_open ? "已打开" : "已关闭"]] : []),
  ];
}

function renderResults() {
  const completed = current.jobs.filter((job) => job.status === "completed");
  const last = completed.at(-1);
  if (last?.job_id !== latestRead) {
    latestRead = last?.job_id;
    selectedRead = latestRead;
  }
  const job = completed.find((item) => item.job_id === selectedRead);
  byId("results-empty").hidden = Boolean(job);
  byId("result-data").hidden = !job;
  byId("result-tabs").replaceChildren(...completed.map((item) => {
    const tab = element("button", `${item.wavelength_nm} nm`);
    tab.type = "button";
    tab.setAttribute("aria-pressed", String(item.job_id === selectedRead));
    tab.addEventListener("click", () => {
      selectedRead = item.job_id;
      renderResults();
      byId("result-tabs").querySelector('[aria-pressed="true"]').focus();
    });
    return tab;
  }));
  if (!job) return;

  const wellLabels = { ok: "正常", empty: "空孔", saturated: "饱和" };
  const formatOd = (value) => value === null ? "·" : value.toFixed(4);
  byId("result-info").textContent = `${job.wavelength_nm} nm · ${job.plate_id} / ${job.job_id}`;
  byId("wells").replaceChildren(...job.measurements.map(({ well, absorbance_od, status }) => {
    const row = element("tr");
    row.append(element("td", well), element("td", formatOd(absorbance_od)), element("td", wellLabels[status]));
    return row;
  }));

  const measurements = new Map(job.measurements.map((well) => [well.well, well]));
  const cells = [element("span", ""), ...Array.from({ length: 12 }, (_, i) => element("span", i + 1))];
  for (const row of "ABCDEFGH") {
    cells.push(element("span", row));
    for (let column = 1; column <= 12; column++) {
      const name = `${row}${column}`;
      const measure = measurements.get(name);
      const well = element("span", "", "well");
      well.dataset.status = measure?.status || "unmeasured";
      setLabel(well, "title", measure ? `${name} · ${formatOd(measure.absorbance_od)} OD · ${wellLabels[measure.status]}` : `${name} · 未读取`);
      if (measure?.status === "ok") {
        const intensity = Math.round(20 + Math.min(measure.absorbance_od, 4) * 18);
        well.style.backgroundColor = `color-mix(in srgb, #3d5fa3 ${intensity}%, var(--fill2))`;
      }
      cells.push(well);
    }
  }
  byId("plate").replaceChildren(...cells);
}

const curveColors = ["#0065c7", "#a44320", "#157863", "#7048a2"];
const chartTick = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 3 });
const tableNumber = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });

function plotProtein(result) {
  const canvas = byId("protein-plot");
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height || !result.curves.length) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.scale(ratio, ratio);
  const inset = { top: 12, left: 64, right: 14, bottom: 43 };
  const w = width - inset.left - inset.right, h = height - inset.top - inset.bottom;
  if (w <= 0 || h <= 0) return;
  const x = result.curves.flatMap((curve) => curve.x);
  const y = result.curves.flatMap((curve) => curve.y);
  const xMin = Math.min(...x), xMax = Math.max(...x);
  const yMin = Math.min(...y), yMax = Math.max(...y);
  const padding = (yMax - yMin || Math.abs(yMax) || 1) * .08;
  const lo = yMin - padding, hi = yMax + padding;
  const cx = (value) => inset.left + ((value - xMin) / (xMax - xMin || 1)) * w;
  const cy = (value) => inset.top + (1 - (value - lo) / (hi - lo)) * h;

  ctx.font = "11px -apple-system, BlinkMacSystemFont, \"PingFang SC\", sans-serif";
  const theme = getComputedStyle(canvas);
  ctx.strokeStyle = theme.getPropertyValue("--sep").trim();
  ctx.fillStyle = theme.getPropertyValue("--label2").trim();
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (let idx = 0; idx <= 4; idx++) {
    const value = lo + idx * (hi - lo) / 4;
    const at = cy(value);
    ctx.beginPath();
    ctx.moveTo(inset.left, at);
    ctx.lineTo(width - inset.right, at);
    ctx.stroke();
    ctx.fillText(chartTick.format(value), inset.left - 6, at);
  }
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let idx = 0; idx <= 4; idx++) {
    const value = xMin + idx * (xMax - xMin) / 4;
    ctx.fillText(chartTick.format(value), cx(value), height - inset.bottom + 5);
  }
  ctx.font = "12px -apple-system, BlinkMacSystemFont, \"PingFang SC\", sans-serif";
  ctx.fillText(localize(result.x_label), inset.left + w / 2, height - 17, w);
  ctx.save();
  ctx.translate(2, inset.top + h / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(localize(result.y_label), 0, 0, h);
  ctx.restore();

  for (const [index, curve] of result.curves.entries()) {
    ctx.strokeStyle = curveColors[index % curveColors.length];
    ctx.lineWidth = 2;
    ctx.setLineDash(index % 2 ? [5, 3] : []);
    ctx.beginPath();
    curve.x.forEach((value, at) => {
      if (at === 0) ctx.moveTo(cx(value), cy(curve.y[at]));
      else ctx.lineTo(cx(value), cy(curve.y[at]));
    });
    ctx.stroke();
  }
}

function proteinResult() {
  return displayedProteinJob()?.result;
}

function displayedProteinJob() {
  const completed = current?.jobs.filter((job) => job.status === "completed") || [];
  const last = completed.at(-1);
  if (proteinPipeline && latestRead !== last?.job_id) {
    latestRead = selectedRead = last?.job_id;
  }
  return proteinPipeline ? completed.find((job) => job.job_id === selectedRead) : last;
}

function renderProteinResults() {
  const job = displayedProteinJob(), result = job?.result;
  const titles = { sec: "模拟 SEC 色谱", bli: "模拟结合与解离曲线", panta: "模拟热转变曲线" };
  const title = proteinPipeline ? titles[job?.station] || "仪器读数" : proteinStations[proteinId].readout;
  if (proteinPipeline) {
    const tabs = byId("result-tabs");
    setLabel(tabs, "aria-label", "选择仪器读数");
    tabs.replaceChildren(...current.jobs.filter((item) => item.status === "completed").map((item) => {
      const button = element("button", stationLabels[item.station]);
      button.type = "button";
      button.setAttribute("aria-pressed", String(item === job));
      button.addEventListener("click", () => {
        selectedRead = item.job_id;
        renderProteinResults();
      });
      return button;
    }));
  }
  const empty = byId("results-empty");
  setText(byId("results-title"), title);
  setText(empty, current.state.event === "measurement_failed" ? "测量失败，未生成曲线。" : "测量完成后显示曲线。");
  empty.hidden = Boolean(result);
  byId("protein-data").hidden = !result;
  if (!result) return;
  setLabel(byId("protein-plot"), "aria-label", `${title}，横轴 ${result.x_label}，纵轴 ${result.y_label}`,
    `${english(title)}, x-axis ${english(result.x_label)}, y-axis ${english(result.y_label)}`);
  byId("protein-legend").replaceChildren(...result.curves.map((curve, index) => {
    const entry = element("li");
    const swatch = element("span", "", "curve-swatch");
    swatch.setAttribute("aria-hidden", "true");
    swatch.style.setProperty("--curve-color", curveColors[index % curveColors.length]);
    entry.append(swatch, element("span", curve.label));
    return entry;
  }));
  byId("protein-summary").replaceChildren(...result.summary.map(({ label, value }) => {
    const row = element("div");
    row.append(element("dt", label), element("dd", String(value)));
    return row;
  }));
  const fractions = result.fractions || [];
  byId("protein-fractions").hidden = !fractions.length;
  byId("fraction-rows").replaceChildren(...fractions.map(({ well, start_ml, end_ml, volume_ul }) => {
    const row = element("tr");
    row.append(element("td", well), element("td", `${tableNumber.format(start_ml)} 至 ${tableNumber.format(end_ml)}`),
      element("td", tableNumber.format(volume_ul)));
    return row;
  }));
  plotProtein(result);
}

// Transport buttons per demo: step while the run can advance and nothing is in flight, reset once the
// run has moved (or failed at its first step), play whenever the run is loaded. Hidden off the demo area.
function renderControls() {
  if (staged?.view === "world") {
    renderWorldControls(worldController?.getState());
    return;
  }
  const demoView = (staged?.view === "demo" || inReplay()) && !isWorkcell(staged);
  byId("demo-controls").hidden = !demoView;
  if (!demoView) return;
  if (staged.id === DNA_RAIL_AUTOMATION_ID) {
    renderDnaRailAutomation();
    return;
  }
  const atStart = !current || (current.events.length <= 1 && !current.done
    && (byId("notice").hidden || Boolean(byId("notice").dataset.routeNotice)));
  byId("step").disabled = !current || busy || playing || current.done;
  byId("reset").disabled = !current || busy || atStart;
  byId("play").disabled = !current || (busy && !playing);
  const name = flexDemo ? "移液演示" : protein ? "表征演示" : proteinPipeline ? "蛋白流水线" : pipeline ? "流水线" : "读板演示";
  const label = playing ? "暂停" : `${current?.done ? "重播" : "运行"}${name}`;
  byId("replay-track").hidden = !inReplay() || !recording;
  if (inReplay() && recording) {
    const length = recording.frames.length;
    byId("replay-prev").disabled = !frame || busy;
    const range = byId("replay-seek");
    range.max = String(length);
    range.value = String(frame + 1);
    range.disabled = busy;
    byId("replay-position").textContent = String(frame + 1) + " / " + length;
  }
  setText(byId("play-label"), inReplay() && !playing ? (current?.done ? "重新播放" : "播放") : label);
  byId("play").dataset.icon = playing ? "pause" : "play";
}

function setPlaying(next) {
  clearTimeout(timer);
  playing = next;
  scene?.setPlaybackActive(playing);
  renderControls();
  renderBadge();
}

async function fetchJson(url, method = "GET") {
  const response = await fetch(url, { method, cache: "no-store" });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.error || `本地仿真服务返回 ${response.status}`);
  }
  return response.json();
}

// Playback exposes only the event and job history at the selected instant.
function recordedState(at) {
  const { metadata, frames } = recording;
  frame = Math.max(0, Math.min(at, frames.length - 1));
  return { ...metadata, ...frames[frame], events: frames.slice(0, frame + 1).map(item => item.state) };
}

function seekRecording(at) {
  if (!inReplay() || !recording || busy) return;
  setPlaying(false);
  selectedRead = latestRead = undefined;
  current = recordedState(at);
  renderState({ immediate: true });
  renderControls();
}

byId("replay-prev").addEventListener("click", () => seekRecording(frame - 1));
byId("replay-seek").addEventListener("input", event => seekRecording(event.target.valueAsNumber - 1));

// One demo request. A response that arrives after the view changed is dropped.
async function request(action) {
  const g = gen;
  busy = true;
  renderControls();
  try {
    const previousLayout = pipeline && action === "reset" && JSON.stringify(current?.layout);
    let next;
    if (inReplay()) {
      if (!recording) {
        const result = await fetchJson("/api/replay/" + demo);
        if (g !== gen) return false;
        if (!Array.isArray(result.frames) || !result.frames.length || !result.frames.at(-1).done) {
          throw new Error("Incomplete example recording");
        }
        recording = result;
      }
      next = recordedState(action === "step" ? frame + 1 : 0);
      if (action === "reset") selectedRead = latestRead = undefined;
    } else {
      next = await fetchJson(`${endpoint}/${action}`, action === "state" ? "GET" : "POST");
    }
    if (g !== gen) return false;
    if (classifyLivePayload(next) !== "legacy_demo") {
      throw new Error("历史演示接口收到了非演示结构，已拒绝混用。");
    }
    current = next;
    const noticeNode = byId("notice");
    if (action !== "state" || !noticeNode.dataset.routeNotice) {
      noticeNode.hidden = true;
      delete noticeNode.dataset.routeNotice;
    }
    if (previousLayout && previousLayout !== JSON.stringify(current.layout)) await showWorkcell(g);
    else renderState();
    return g === gen;
  } catch (error) {
    if (g !== gen) return false;
    setPlaying(false);
    showError(error);
    return false;
  } finally {
    if (g === gen) {
      busy = false;
      renderControls();
    }
  }
}

function schedulePlayback() {
  if (current.done) setPlaying(false);
  if (!playing) return;
  const flexMs = pipeline ? scene?.flexPlaybackMs() ?? 0 : 0;
  const delay = flexMs > 0 ? flexMs + 150
    : current.state.transfer?.trajectory ? ARM_PLAYBACK_MS + 150
      : current.state.event === "transfer_failed" || current.state.state === "faulted" ? 1600
        : proteinPipeline && !current.state.transfer ? 360 : 950;
  timer = setTimeout(playNext, delay);
}

async function playNext() {
  if (!playing || busy) return;
  if (pipeline && scene?.flexPlaybackMs() > 0) {
    schedulePlayback();
    return;
  }
  if (await request("step")) schedulePlayback();
}

byId("play").addEventListener("click", async () => {
  if (staged?.view === "world") {
    if (!worldController?.isReady()) return;
    worldController.setPolling(!worldController.isPolling());
    return;
  }
  if (dnaRailAutomationReady()) {
    if (scene.continuous) scene.pauseClip();
    else scene.playClip();
    renderDnaRailAutomation();
    return;
  }
  if (!current) return;
  if (playing) {
    setPlaying(false);
    return;
  }
  if (busy) return;
  if (current.done && !await request("reset")) return;
  setPlaying(true);
  await playNext();
});
byId("step").addEventListener("click", () => {
  if (staged?.view === "world") {
    worldController?.refresh();
    return;
  }
  if (demo === DNA_RAIL_AUTOMATION_ID) {
    if (!dnaRailAutomationReady()) return;
    const seconds = scene.playbackSeconds();
    const { manifest, period } = scene.assembly;
    const nextHold = manifest.holds.find(({ t }) => t > seconds);
    scene.setPlaybackTime(nextHold?.t ?? period);
    return;
  }
  request("step");
});
byId("reset").addEventListener("click", () => {
  if (staged?.view === "world") {
    resetWorkcellView();
    worldController?.reset();
    return;
  }
  if (demo === DNA_RAIL_AUTOMATION_ID) {
    if (dnaRailAutomationReady()) scene.setPlaybackTime(0);
    return;
  }
  setPlaying(false);
  request("reset");
});
byId("home").addEventListener("click", resetWorkcellView);
function toggleInspectionClip() {
  if (scene?.continuous) scene.pauseClip();
  else scene?.playClip();
}
byId("inspection-play").addEventListener("click", toggleInspectionClip);
byId("inspection-play-icon").addEventListener("click", toggleInspectionClip);
byId("inspection-restart").addEventListener("click", () => scene?.playClip({ restart: true }));
// Each inspection keeps the card switch and the corresponding header button in sync.
function setInspectionOpen(open, { apply = true, secondary = false } = {}) {
  const suffix = secondary ? "-secondary" : "";
  byId(`asset-inspect${suffix}`).checked = open;
  const button = byId(`inspect-toggle${suffix}`);
  button.setAttribute("aria-pressed", String(open));
  const primary = instrument?.view.inspection;
  const inspection = secondary ? primary?.secondary : primary;
  setText(byId(`inspect-label${suffix}`), inspection?.open_label || "");
  const label = inspection ? (open ? inspection.close_label : inspection.open_label) : "打开部件";
  setLabel(button, "title", label);
  setLabel(button, "aria-label", label);
  if (apply && (inspection || (!secondary && instrument?.view.assembly))) scene?.setInspection(open, { secondary });
}
for (const secondary of [false, true]) {
  const suffix = secondary ? "-secondary" : "";
  byId(`asset-inspect${suffix}`).addEventListener("change", ({ currentTarget: toggle }) => {
    setInspectionOpen(toggle.checked, { secondary });
  });
  byId(`inspect-toggle${suffix}`).addEventListener("click", ({ currentTarget: button }) => {
    setInspectionOpen(button.getAttribute("aria-pressed") !== "true", { secondary });
  });
}
byId("query").addEventListener("input", (event) => setQuery(event.target.value));
byId("query").addEventListener("keydown", (event) => {
  if (event.key === "Escape") setQuery("");
});
byId("query-clear").addEventListener("click", () => {
  setQuery("");
  byId("query").focus();
});
addEventListener("resize", updateInsets);
matchMedia("(max-width: 760px)").addEventListener("change", () => {
  const row = byId("lab-list").querySelector(".row-link[aria-current]");
  if (row && !byId("lab-list").hidden) reveal(row);
});
byId("detail-toggle").addEventListener("click", () => setFolded(byId("detail").dataset.collapsed !== "true"));

// Arrow keys in the list move the selection (Home and End jump to the ends); down from the search field
// enters the list. Each move replaces the history entry, so back returns to where the keys started.
function moveSelection(event, rows, from) {
  const keys = { ArrowDown: 1, ArrowUp: -1, Home: -Infinity, End: Infinity };
  if (!(event.key in keys) || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey || !rows.length) return;
  event.preventDefault();
  const step = keys[event.key];
  const index = Number.isFinite(step) ? Math.min(rows.length - 1, Math.max(0, from + step)) : step < 0 ? 0 : rows.length - 1;
  const row = rows[index];
  row.focus({ preventScroll: true });
  reveal(row);
  if (staged.view === "overview" && row.dataset.instrument) selectOverview(row.dataset.instrument, "keyboard", true);
  else if (row.getAttribute("aria-current") !== "page") navigate(rowRoute(row), { replace: true });
}
byId("scroll").addEventListener("keydown", (event) => {
  const rows = listRows();
  const focused = rows.indexOf(document.activeElement);
  moveSelection(event, rows, focused >= 0 ? focused : rows.findIndex((row) => row.hasAttribute("aria-current")));
});
byId("query").addEventListener("keydown", (event) => {
  if (event.key !== "ArrowDown") return;
  const rows = listRows();
  const selected = rows.findIndex((row) => row.hasAttribute("aria-current"));
  moveSelection(event, rows, selected >= 0 ? selected - 1 : -1);
});
for (const button of document.querySelectorAll("[data-policy]")) {
  button.addEventListener("click", () => navigate({ view: "demo", id: "protein-pipeline", policy: button.dataset.policy }));
}
onLanguageChange(() => {
  syncArchive();
  if (!byId("lab-list").hidden) {
    const selected = byId("lab-list").querySelector(".row-link[aria-current]");
    if (query) renderInstrumentList();
    else renderLabActions(selected, labOwner(staged));
  }
  updateInsets();
  const result = (protein || proteinPipeline) && current && proteinResult();
  if (result) plotProtein(result);
});
const resized = new ResizeObserver(updateInsets);
for (const node of [byId("tools"), byId("detail"), byId("card"), byId("device-strip")]) resized.observe(node);
new ResizeObserver(() => {
  const result = (protein || proteinPipeline) && current && proteinResult();
  if (result) plotProtein(result);
}).observe(byId("protein-plot"));

// In-page links (list rows, area switch, device pills, the instrument's demo action) open their view
// without a page load; modified clicks keep the browser's own behaviour (new tab, new window).
document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-route]");
  if (!link || event.defaultPrevented || event.button !== 0
    || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const url = new URL(link.href);
  if (url.origin !== location.origin || url.pathname !== "/") return;
  event.preventDefault();
  navigate(link.matches(".row-link") && link.closest(".list") ? rowRoute(link) : parseRoute(url.search));
});
addEventListener("popstate", () => navigate(parseRoute(location.search), { replace: true }));

try {
  scene = new Scene(byId("scene"), { contactShadows: true });
} catch (error) {
  sceneError = `无法启动 3D：${error.message}`;
}
worldController = createLiveWorldController({
  fetchJson: fetchWorldJson,
  scene,
  getCatalogue: () => loadCatalogue(),
  onUpdate: renderWorldView,
  onError: renderWorldError,
});
installWorkcellList();
for (const row of byId("lab-list").querySelectorAll("[data-demo]")) {
  const id = row.dataset.demo;
  if (recordingsFor[id] || cellDemoFor[id] || DEMOS[id]) {
    const badge = element("span", undefined, "activity-tag");
    const count = recordingsFor[id]?.length;
    if (cellDemoFor[id] || DEMOS[id]) setText(badge, "可运行", "Run");
    else setText(badge, `${count} 条回放`, `${count} replays`);
    row.append(badge);
  }
}
const initialRoute = parseRoute(location.search);
syncStageFooter();
navigate(initialRoute, { replace: true });
// Deep links into a run also need the instrument list immediately for selection.
if (initialRoute.view === "demo" || initialRoute.view === "replay") {
  loadCatalogue().catch(() => {
    const retry = element("button", "加载仪器失败，点击重试", "btn");
    retry.addEventListener("click", () => loadCatalogue().catch(() => {}));
    byId("instrument-list").replaceChildren(retry);
  });
}
