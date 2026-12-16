import { setBrandText } from './brand.js';
import { assemblyView, frameWorkcell, lightWorkcell, loadWorkcellAssembly } from './architecture-preview.js';
import { renderSampleLineagePanel } from './sample-lineage.js';
import { commandBox, mountTimedCommand } from './replay-commands.js';
import { OPTICS_ID, validOptics, renderOptics } from './optics-replay.js';

const ROWS = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H'];
const COLS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
const BASE_PLAY_INTERVAL_MS = 2200;
const DISPATCH_RATE = 5;

const DEFAULT_DATA_VIEW = {
  serial_dilution: 'readings',
  schedule_two_plates: 'occupancy',
  device_fault_recovery: 'occupancy',
  unknown_wide_range: 'readings',
  scale_pool: 'readings',
  [OPTICS_ID]: 'readings',
};

const PUBLIC_RECEIPT_KEYS = [
  'step',
  'action',
  'device',
  'plate_id',
  'status',
  'reason',
  't_start_s',
  't_end_s',
  'parameters',
  'reads_count',
];

const UI_TEXT = {
  en: {
    start: 'Start',
    prev: 'Previous step',
    next: 'Next step',
    play: 'Play',
    pause: 'Pause',
    stepOf: (i, n) => `Step ${i} / ${n}`,
    stepWindow: (s, e) => s === e ? formatSeconds(e) : `${formatSeconds(s)} to ${formatSeconds(e)}`,
    simClock: (t) => `Step end · ${formatSeconds(t)}`,
    dataHeading: 'Replay data',
    viewPlate: '96-Well Plate',
    viewReadings: 'Readings',
    viewOccupancy: 'Occupancy',
    viewLineage: 'Sample lineage',
    traceHeading: 'Step-by-Step Trace',
    filterAll: (n) => `All (${n})`,
    filterTurning: (n) => `Key steps (${n})`,
    maglev: 'Twin lanes',
    screening: 'Screening station',
    original: 'Recorded layout',
    mapNote: 'Recorded handoffs are reconstructed in 3D. Select Follow work to see the gripper and tray up close.',
    screeningNote: 'Only matching instruments are highlighted. The original layout has three devices.',
    reset3d: 'Reset view',
    loading3d: 'Loading 3D workcell models...',
    ready3d: 'Drag to orbit, scroll to zoom',
    fallback3d: 'Interactive 3D requires WebGL 2. Readings, plate details and occupancy remain available.',
    error3d: '3D view unavailable. You can still use the timeline and inspect the recording.',
    retry3d: 'Reload 3D',
    gpuLost: '3D is temporarily unavailable. The timeline is still active.',
    plateSealed: 'Heat-sealed',
    plateOpen: 'Unsealed',
    plateSelect: 'Select plate',
    wellEmpty: 'Click any well to inspect public nominal dispense volume and optical readings.',
    wellNominal: 'Nominal dispensed',
    wellRead: 'Latest public readout',
    wellNone: 'No public readout yet',
    legendFill: 'Nominal fill',
    legendSource: 'Source well',
    legendTarget: 'Target well',
    legendRead: 'Read well',
    noReadsYet: 'No optical readout completed at this step yet.',
    jumpFirstRead: 'Jump to first readout step',
    saturatedNote: 'Saturated at 4.0 OD upper limit',
    readsCaption: (job) => {
      if (job.mode === 'fluorescence') {
        return `${job.job_id} · Fluorescence ${job.excitation_nm}/${job.emission_nm} nm (gain ${job.gain ?? 1})`;
      }
      return `${job.job_id} · Absorbance ${job.wavelength_nm ?? 450} nm`;
    },
    occHint: 'Select an interval to inspect the step. Concurrent operations can finish out of order.',
    occEmpty: 'No device occupancy timeline recorded for this view.',
    roleAgent: 'Agent Decision',
    roleInstrument: 'Instrument Execution',
    roleFault: 'Public Fault Event',
    roleScheduler: 'Clock & Scheduling',
    roleArchitecture: 'Architecture Extension',
    tagFault: 'Fault Halt',
    tagDecision: 'Decision',
    tagMilestone: 'Milestone',
    goalLabel: 'Task Goal',
    outcomePassLabel: 'Recorded result · Pass',
    outcomeFailLabel: 'Recorded result · Fail',
    faultAlertLabel: 'Public Fault Interlock',
    verdictPass: (score) => `Recorded score ${Number(score).toFixed(3)} · Pass`,
    verdictFail: (score) => `Recorded score ${Number(score).toFixed(3)} · Fail`,
    verdictRunning: 'Public Replay',
    cliSummary: 'Step details and public receipt',
    cmdHeading: 'CLI commands',
    mismatch: 'Result not reproduced',
    missingEstimate: 'Cannot rescore',
    unverified: 'Unverified record',
    cmdMore: (n) => `+${n} more`,
    detailsActions: 'Step breakdown',
    detailsWells: 'Active wells',
    detailsReceipt: 'Public JSON receipt (S2)',
    loggedAgent: 'Agent archive',
    ruleRun: 'Rule-based replay',
    sourceBadgeScale: 'Architecture Schematic · LabDojo Foundry One Multi-Zone Plan',
    scaleBannerTitle: 'Architecture Schematic · LabDojo Foundry One Multi-Zone Layout Plan',
    scaleBannerBody: (zones, shown, total) =>
      `This layout groups ${shown} of the ${total} catalog instruments into ${zones} standard work zones.`,
    scaleBoundaryLabel: 'Layout only',
    scaleBoundaryBody: 'No run data is attached to this schematic.',
    scaleMetric1: (zones) => `${zones} Standard Zones`,
    scaleMetric2: (shown, total) => `${shown} / ${total} Catalog Process Instruments`,
    scaleMetric3: '4-Zone Catalog Layout',

    l5EngNote:
      'The 3D view illustrates recorded events. A ten-plus-meter hall-spanning planar maglev spine is rare in real labs. Note that biosafety containment for the cell zone is not modeled.',
    l5Loading: 'Loading hall…',
    l5Ready: 'Drag to orbit, scroll to zoom',
    l5RoleTransport: 'Maglev Transport',
    recordedPolicy: 'Rule-based simulation',
    motionNote: '3D motion, including empty returns, is illustrative',
    upcoming: 'Upcoming step',
    l5AssayDls: 'DLS Size & PDI',
    l5AssayViability: '24 h Cell Viability',
    l5AssayQpcr: 'RT-qPCR Curves',
    l5NextRead: (n) => `Next reading · Step ${n}`,
    l5ShowFinal: 'View final results',
    l5PlateQuarantined: 'Quarantined',
    l5HandoffsTitle: 'Maglev Spine Handoffs',
    scrubberLabel: 'Replay step scrubber',
    speedTitle: 'Toggle playback speed (1x / 2x)',
    loadingRun: 'Loading replay…',
    loadError: 'Could not load this replay. Retry or choose another run.',
    retry: 'Retry',
    compactReplay: 'Showing the recording without 3D. The timeline and readings are available below.',
  },
  zh: {
    start: '起点',
    prev: '上一步',
    next: '下一步',
    play: '播放',
    pause: '暂停',
    stepOf: (i, n) => `第 ${i} / ${n} 步`,
    stepWindow: (s, e) => s === e ? formatSeconds(e) : `${formatSeconds(s)} 至 ${formatSeconds(e)}`,
    simClock: (t) => `本步结束 · ${formatSeconds(t)}`,
    dataHeading: '回放数据',
    viewPlate: '96 孔板',
    viewReadings: '公开读数',
    viewOccupancy: '设备占用',
    viewLineage: '样品谱系',
    traceHeading: '逐步轨迹',
    filterAll: (n) => `全部 ${n}`,
    filterTurning: (n) => `关键步 ${n}`,
    maglev: '磁悬浮双道图',
    screening: '筛选工作站',
    original: '原始布局',
    mapNote: '按记录的交接事件重建动作。选择「跟随作业」可近看夹爪和托盘。',
    screeningNote: '仅高亮与记录匹配的仪器。原始布局包含三台设备。',
    reset3d: '复位视角',
    loading3d: '正在加载 3D 工作站模型...',
    ready3d: '拖动旋转视角，滚轮缩放',
    fallback3d: '交互式 3D 视图需要 WebGL 2。你仍可查看下方的读数、孔板与设备占用。',
    error3d: '3D 视图加载失败。仍可使用时间轴和查看回放记录。',
    retry3d: '重新加载 3D',
    gpuLost: '3D 暂时中断，时间轴仍可使用。',
    plateSealed: '已热封膜',
    plateOpen: '未封膜',
    plateSelect: '切换样品板',
    wellEmpty: '点击任意孔位，查看公开标称加样体积与光学读数。',
    wellNominal: '公开标称体积',
    wellRead: '最新公开读数',
    wellNone: '当前步骤尚无光学读数',
    legendFill: '标称液量',
    legendSource: '取液源孔',
    legendTarget: '加液目标孔',
    legendRead: '读板孔位',
    noReadsYet: '当前步骤之前尚未完成光学读板。',
    jumpFirstRead: '跳至首次读板步骤',
    saturatedNote: '触及 4.0 OD 吸光度上限饱和',
    readsCaption: (job) => {
      if (job.mode === 'fluorescence') {
        return `${job.job_id} · 荧光 ${job.excitation_nm}/${job.emission_nm} nm（增益 ${job.gain ?? 1}）`;
      }
      return `${job.job_id} · 吸光度 ${job.wavelength_nm ?? 450} nm`;
    },
    occHint: '点击色条查看对应步骤。并行任务按各自的完成时间定位。',
    occEmpty: '当前视图暂无设备占用时间线。',
    roleAgent: '科学 Agent 决策',
    roleInstrument: '仪器执行与观测',
    roleFault: '公开故障停机',
    roleScheduler: '时钟调度推进',
    roleArchitecture: '架构扩展示意',
    tagFault: '故障中断',
    tagDecision: '决策点',
    tagMilestone: '里程碑',
    goalLabel: '任务目标',
    outcomePassLabel: '记录结果 · 通过',
    outcomeFailLabel: '记录结果 · 未通过',
    faultAlertLabel: '公开故障互锁',
    verdictPass: (score) => `记录得分 ${Number(score).toFixed(3)} · 通过`,
    verdictFail: (score) => `记录得分 ${Number(score).toFixed(3)} · 未通过`,
    verdictRunning: '公开回放',
    cliSummary: '操作明细与公开回执',
    cmdHeading: 'CLI 命令',
    mismatch: '原结果未复现',
    missingEstimate: '缺少结构化提交 · 无法复算',
    unverified: '记录待核验',
    cmdMore: (n) => `+${n} 条`,
    detailsActions: '本步操作明细',
    detailsWells: '涉及孔位',
    detailsReceipt: '公开 JSON 回执 (S2)',
    loggedAgent: '模型历史记录',
    ruleRun: '规则策略回放',
    sourceBadgeScale: '架构示意 · LabDojo Foundry One 多工区规划',
    scaleBannerTitle: '架构示意 · LabDojo Foundry One 多工区规划',
    scaleBannerBody: (zones, shown, total) =>
      `从 ${total} 台目录仪器中选取 ${shown} 台，按 ${zones} 个标准工区排列。`,
    scaleBoundaryLabel: '工区布局示意',
    scaleBoundaryBody: '此布局未附运行数据。',
    scaleMetric1: (zones) => `${zones} 个标准工区`,
    scaleMetric2: (shown, total) => `展示 ${shown} / ${total} 台目录工艺仪器`,
    scaleMetric3: '四工区目录布局',

    l5EngNote:
      '3D 动作用于示意记录中的事件。十几米跨厅的平面磁浮主干在现实中少见，细胞工区的生物安全隔离未建模。',
    l5Loading: '正在加载车间…',
    l5Ready: '拖动旋转视角，滚轮缩放',
    l5RoleTransport: '磁浮跨岛转运',
    recordedPolicy: '规则策略仿真记录',
    motionNote: '3D 动作含空载回程示意',
    upcoming: '后续步骤',
    l5AssayDls: 'DLS 粒径与 PDI',
    l5AssayViability: '24 h 细胞活力',
    l5AssayQpcr: 'RT-qPCR 扩增曲线',
    l5NextRead: (n) => `下一条读数 · 第 ${n} 步`,
    l5ShowFinal: '查看终局',
    l5PlateQuarantined: '已隔离',
    l5HandoffsTitle: '磁浮跨岛交接记录',
    scrubberLabel: '回放步骤进度条',
    speedTitle: '切换播放倍速 (1x / 2x)',
    loadingRun: '正在加载回放…',
    loadError: '回放加载失败，请重试或选择其他记录。',
    retry: '重新加载',
    compactReplay: '当前以简洁模式回放，可在下方查看时间轴和读数。',
  },
};

function formatSeconds(sec) {
  const n = Number(sec || 0);
  if (!Number.isFinite(n)) return '0 s';
  if (Number.isInteger(n)) return `${n} s`;
  return `${n.toFixed(1)} s`;
}

function localized(obj, lang) {
  if (!obj) return '';
  if (typeof obj === 'string') return obj;
  return obj[lang] ?? obj.en ?? obj.zh ?? '';
}

function escapeHtml(str) {
  return String(str ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function stepCliCommands(step) {
  if (Array.isArray(step?.cli_commands)) {
    return step.cli_commands;
  }
  return [];
}

function plateKeyOrder(platesObj, activePlateId) {
  const keys = Object.keys(platesObj || {});
  if (!keys.length) return [];
  if (activePlateId && keys.includes(activePlateId)) {
    return [activePlateId, ...keys.filter((k) => k !== activePlateId)];
  }
  return keys;
}

function publicReceiptProjection(step) {
  const raw = step?.receipt || {};
  const out = {};
  for (const key of PUBLIC_RECEIPT_KEYS) {
    if (key in raw) {
      out[key] = raw[key];
    }
  }
  if (!('step' in out)) out.step = (step?.index ?? 0) + 1;
  if (!('action' in out)) out.action = step?.action ?? null;
  if (!('device' in out)) out.device = step?.device?.id ?? null;
  if (!('plate_id' in out)) out.plate_id = step?.plate_id ?? null;
  if (!('status' in out)) out.status = step?.status ?? null;
  if (!('reason' in out)) out.reason = step?.reason ?? null;
  if (!('t_start_s' in out)) out.t_start_s = step?.t_start ?? 0;
  if (!('t_end_s' in out)) out.t_end_s = step?.t_end ?? 0;
  if (!('parameters' in out)) out.parameters = 0;
  if (!('reads_count' in out)) out.reads_count = (step?.reads || []).length;
  return out;
}

function isTurningStep(run, step) {
  if (!step) return false;
  if (step.status === 'failed') return true;
  if (step.decision && step.decision.kind) return true;
  if (step.decision) return true;
  return (run?.milestones || []).includes(step.index);
}

function formatActiveWells(active) {
  if (!active || typeof active !== 'object') return '';
  const parts = [];
  if (active.sources?.length) parts.push(`src: ${active.sources.join(', ')}`);
  if (active.targets?.length) parts.push(`dst: ${active.targets.join(', ')}`);
  if (active.read?.length) parts.push(`read: ${active.read.join(', ')}`);
  return parts.join(' | ');
}

export function initReplayStage(initialLang = 'en', preview = null) {
  const root = preview?.root ?? document.getElementById('replay-stage');
  if (!root) return { setLang: () => {}, focusActiveTab: () => {} };

  const els = {
    tabs: root.querySelector('#rs-tabs'),
    runState: root.querySelector('#rs-run-state'),
    runMessage: root.querySelector('#rs-run-message'),
    retry: root.querySelector('#rs-retry'),
    variantBar: root.querySelector('#rs-variant-bar'),
    budgetSummary: root.querySelector('#rs-budget-summary'),
    sourceBadge: root.querySelector('#rs-source-badge'),
    verdictPill: root.querySelector('#rs-verdict-pill'),
    layoutA: root.querySelector('#rs-layout-a'),
    toolbar: root.querySelector('#rs-toolbar'),
    clock: root.querySelector('#rs-clock'),
    stepCounter: root.querySelector('#rs-step-counter'),
    scrubber: root.querySelector('#rs-scrubber'),
    scrubberLabel: root.querySelector('#rs-scrubber-label'),
    speedBtn: root.querySelector('#rs-speed-btn'),
    pauseArrival: root.querySelector('#rs-pause-arrival'),
    btnStart: root.querySelector('#rs-btn-start'),
    btnPrev: root.querySelector('#rs-btn-prev'),
    btnPlay: root.querySelector('#rs-btn-play'),
    btnNext: root.querySelector('#rs-btn-next'),
    dataHeading: root.querySelector('#rs-data-heading'),
    viewBar: root.querySelector('#rs-view-tabs'),
    viewBtns: Array.from(root.querySelectorAll('#rs-view-tabs [role="tab"]')),
    viewLineageBtn: root.querySelector('#rs-view-tabs [data-rs-view="lineage"]'),
    picker: root.querySelector('#rs-layout-picker'),
    maglev: root.querySelector('#rs-layout-maglev'),
    original: root.querySelector('#rs-layout-original'),
    mapNote: root.querySelector('#rs-layout-note'),
    pin: root.querySelector('#rs-station-pin'),
    panel3d: root.querySelector('#rs-panel-3d'),
    panelPlate: root.querySelector('#rs-panel-plate'),
    panelReadings: root.querySelector('#rs-panel-readings'),
    panelOccupancy: root.querySelector('#rs-panel-occupancy'),
    panelLineage: root.querySelector('#rs-panel-lineage'),
    panelScale: root.querySelector('#rs-panel-scale'),
    dispatchPanel: root.querySelector('#rs-dispatch'),
    colourCards: root.querySelector('#rs-colour-cards'),
    canvas3d: root.querySelector('#rs-3d-canvas'),
    status3d: root.querySelector('#rs-3d-status'),
    loc3d: root.querySelector('#rs-3d-loc'),
    reset3d: root.querySelector('#rs-3d-reset'),
    fallback3d: root.querySelector('#rs-3d-fallback'),
    retry3d: root.querySelector('#rs-3d-retry'),
    sideStep: root.querySelector('#rs-side-step'),
    sideRole: root.querySelector('#rs-side-role'),
    sidePlate: root.querySelector('#rs-side-plate'),
    sideTime: root.querySelector('#rs-side-time'),
    sideDevice: root.querySelector('#rs-side-device'),
    sideTimeLapse: root.querySelector('#rs-side-timelapse'),
    sideTitle: root.querySelector('#rs-side-title'),
    sideSummary: root.querySelector('#rs-side-summary'),
    sideCallout: root.querySelector('#rs-side-callout'),
    sideCalloutLabel: root.querySelector('#rs-side-callout-label'),
    sideCalloutText: root.querySelector('#rs-side-callout-text'),
    traceHeading: root.querySelector('#rs-trace-heading'),
    traceCount: root.querySelector('#rs-trace-count'),
    opticsFilters: root.querySelector('#rs-optics-filters'),
    byCommand: root.querySelector('#rs-optics-calls'),
    scope: root.querySelector('#rs-optics-scope'),
    traceFilter: root.querySelector('#rs-trace-filter'),
    traceFilterBtns: Array.from(root.querySelectorAll('#rs-trace-filter [data-rs-filter]')),
    traceScroll: root.querySelector('#rs-trace-scroll'),
    traceList: root.querySelector('#rs-trace-list'),
    currentCommand: root.querySelector('#rs-current-command'),
  };

  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const state = {
    lang: initialLang === 'zh' ? 'zh' : 'en',
    manifest: null,
    runsCache: new Map(),
    activeTabId: 'serial_dilution',
    l5Variant: 'adaptive',
    l5SelectedAssay: 'auto',
    activeDataView: DEFAULT_DATA_VIEW.serial_dilution,
    explicitViewFromHash: false,
    stepIndex: preview?.startIndex() ?? 0,
    speed: 1,
    traceFilter: 'all',
    expandedReceiptStep: null,
    expandedCmdStep: null,
    traceCmdScopeKey: null,
    selectedPlateId: null,
    selectedWellId: null,
    selectedReadJobId: null,
    lineagePlateId: null,
    lineageWellId: null,
    playing: false,
    playTimer: null,
    dispatchPhase: 1,
    dispatchFrame: null,
    dispatchReadout: null,
    platePlayer: null,
    platePlayerRunId: null,
    plateAnimFrame: null,
    platePhase: 1,
    scene: null,
    sceneModulePromise: null,
    preferOriginal: true,
    stationPoint: null,
    mapLoad: null,
    mountedLayoutKey: null,
    sceneLoadToken: 0,
    tabLoadToken: 0,
    loadStatus: 'loading',
    loadController: null,
    sceneUnavailable: false,
    sceneLost: false,
    lastScrolledKey: null,
    l5RecordedData: null,
    l5Stage: null,
    l5InitPromise: null,
    l5Canvas: null,
    l5LostCanvas: null,
    l5ModulePromise: null,
    l5Unavailable: false,
    l5LoadToken: 0,
    l5NoteBar: null,
  };

  let cachedWebGL2Support = null;
  function supportsWebGL2() {
    if (new URLSearchParams(location.search).get('nowebgl') === '1') return false;
    if (cachedWebGL2Support !== null) return cachedWebGL2Support;
    try {
      const probe = document.createElement('canvas');
      const gl = probe.getContext('webgl2');
      cachedWebGL2Support = Boolean(gl);
      gl?.getExtension?.('WEBGL_lose_context')?.loseContext?.();
      return cachedWebGL2Support;
    } catch {
      cachedWebGL2Support = false;
      return false;
    }
  }

  function isL5FallbackMode() {
    return window.innerWidth < 320 || state.l5Unavailable || !supportsWebGL2();
  }

  // A recording must remain navigable even when its optional 3D layer is unavailable.
  function isOptics() {
    return state.activeTabId === OPTICS_ID;
  }

  function isTimed() {
    return isOptics();
  }

  function isPlateCell() {
    return stationMaps[state.activeTabId] === 'plate_analysis_cell';
  }

  function releasePlatePlayer() {
    if (!state.platePlayer) return;
    state.platePlayer.dispose();
    state.platePlayer = null;
    state.platePlayerRunId = null;
  }

  function hallVariant() {
    return isOptics() ? 'optics' : state.l5Variant;
  }

  function isRecordedHall() {
    const tab = currentTab();
    if (isOptics()) return tab?.kind === 'recorded_optics' && tab.primary_run === OPTICS_ID &&
      tab.physics_kernel_coupled === true && tab.scored === false;
    return tab?.kind === 'recorded_hall' && tab.physics_kernel_coupled === true;
  }

  function isL53DActive() {
    return isRecordedHall() && !isL5FallbackMode();
  }

  function isLineageTabSupported() {
    return state.activeTabId !== 'scale_pool' && !isTimed();
  }

  function ui() {
    return UI_TEXT[state.lang] || UI_TEXT.en;
  }

  function currentTab() {
    return state.manifest?.tabs?.find((tb) => tb.id === state.activeTabId) || null;
  }

  function activeRunId() {
    const tab = currentTab();
    if (!tab || tab.kind !== 'replay') return null;
    if (tab.id === 'serial_dilution' && new URLSearchParams(location.search).get('run') === 'serial_dilution_blind') {
      return 'serial_dilution_blind';
    }
    return tab.primary_run;
  }

  function activeL5Variant() {
    return state.l5RecordedData?.variants?.[hallVariant()] || null;
  }

  function activeRun() {
    if (state.loadStatus !== 'ready') return null;
    if (isRecordedHall()) return activeL5Variant();
    const rid = activeRunId();
    return rid ? state.runsCache.get(rid) || null : null;
  }

  function stopPlayback() {
    if (state.dispatchFrame !== null) {
      cancelAnimationFrame(state.dispatchFrame);
      state.dispatchFrame = null;
    }
    if (state.plateAnimFrame !== null) {
      cancelAnimationFrame(state.plateAnimFrame);
      state.plateAnimFrame = null;
    }
    if (state.playTimer !== null) {
      window.clearInterval(state.playTimer);
      state.playTimer = null;
    }
    if (state.playing) {
      state.playing = false;
      updatePlayButton();
    }
    if (isTimed() && state.l5Stage?.ready) state.l5Stage.lighting?.invalidate();
    state.l5Stage?.setPlaying?.(false, state.speed);
    state.l5Stage?.setFreeze?.(true);
  }

  function updatePlayButton() {
    state.scene?.setPlaybackActive?.(state.playing && !isRecordedHall());
    if (!els.btnPlay) return;
    const t = ui();
    els.btnPlay.textContent = state.playing ? t.pause : t.play;
    els.btnPlay.setAttribute('aria-pressed', String(state.playing));
  }

  function setDispatchTime(run, seconds, requestedStep = null) {
    const at = Math.min(run.duration_s, Math.max(0, Number(seconds) || 0));
    const tol = 1e-5;
    // The exact end of a step belongs to its receipt. Just after it the next
    // step starts. An explicit step in a shared URL can select the start boundary.
    const req = run.steps[requestedStep];
    let idx = req && Math.abs(req.t_start_s - at) <= tol
      ? requestedStep
      : run.steps.findIndex(s => s.t_end_s + tol >= at);
    if (idx < 0) idx = run.steps.length - 1;
    state.stepIndex = idx;
    const { t_start_s: start_s, t_end_s: end_s } = run.steps[state.stepIndex];
    if (at >= end_s - tol) state.dispatchPhase = 1;
    else if (at <= start_s + tol) state.dispatchPhase = 0;
    else state.dispatchPhase = Math.max(0, Math.min(1, (at - start_s) / (end_s - start_s)));
  }

  function drawDispatchPhase() {
    const phase = state.dispatchPhase;
    state.dispatchReadout?.(phase);
    if (preview && state.playing) syncUrlState();
    const stage = state.l5Stage;
    if (stage?.ready && isL53DActive() && stage.currentStepIndex === state.stepIndex &&
        stage.stepPhase !== phase) {
      stage.setPhase(phase, { updateShadow: !state.playing || phase === 1 || phase === 0 });
    }
  }

  // One clock drives the labels, dock occupancy and moving carrier, including
  // pause/resume, reduced frame rates and 3D loading partway through a step.
  function playDispatch() {
    let last;
    const tick = now => {
      if (!isTimed() || !state.playing) return;
      const run = activeRun();
      if (!run) return stopPlayback();
      if (isL53DActive() && !state.l5Stage?.ready) {
        state.dispatchFrame = requestAnimationFrame(tick);
        last = undefined;
        return;
      }
      if (state.dispatchPhase === 1) {
        if (state.stepIndex === run.steps.length - 1) {
          stopPlayback();
          syncUrlState();
          return;
        }
        state.stepIndex++;
        state.dispatchPhase = 0;
        renderActiveRun();
        syncUrlState();
      }
      const step = run.steps[state.stepIndex];
      const duration = step.t_end_s - step.t_start_s;
      const elapsed = Math.max(0, now - (last ?? now)) / 1000;
      state.dispatchPhase = Math.min(1, state.dispatchPhase + elapsed * DISPATCH_RATE * state.speed / duration);
      drawDispatchPhase();
      if (state.dispatchPhase === 1 && els.pauseArrival.checked &&
          (!isOptics() || step.turn !== run.steps[step.index + 1]?.turn)) {
        pausePlayback();
        return;
      }
      last = now;
      state.dispatchFrame = requestAnimationFrame(tick);
    };
    state.dispatchFrame = requestAnimationFrame(tick);
  }

  function drawPlatePhase(run, step) {
    const mounts = state.platePlayer.evaluateAt(run, step, state.platePhase);
    if (!els.loc3d || !step.plate_id) return;
    const id = step.plate_id;
    const mount = mounts?.[id];
    const slot = step.plates?.[id]?.location_label;
    const zh = state.lang === 'zh';
    let label = slot ? localized(slot, state.lang) : '';
    if (mount?.startsWith('arm_tcp:')) label = zh ? 'PF400 持板' : 'PF400 gripper';
    else if (mount?.startsWith('mover:')) label = zh ? '磁浮转运中' : 'Maglev in transit';
    else if (mount?.startsWith('dock:')) label = zh ? '交接泊位' : 'Transfer dock';
    else if (mount?.startsWith('station:') && state.platePhase < 1) {
      const previous = run.steps[state.stepIndex - 1]?.plates?.[id];
      if (previous && mount !== step.carrier_mounts_end?.[id]) label = localized(previous.location_label, state.lang);
    }
    const text = label ? `${id} · ${label}` : id;
    if (els.loc3d.textContent !== text) els.loc3d.textContent = text;
  }

  function startPlayTimer() {
    if (isTimed()) return playDispatch();
    // The hall advances its own animation clock. Let the actual arrival
    // frame finish before advancing, even at low FPS or after a speed change.
    if (isL53DActive()) {
      if (state.playTimer !== null) {
        window.clearInterval(state.playTimer);
        state.playTimer = null;
      }
      if (state.dispatchFrame !== null) cancelAnimationFrame(state.dispatchFrame);
      const tickHall = () => {
        state.dispatchFrame = null;
        if (!state.playing) return;
        if (!isL53DActive()) return startPlayTimer();
        const stage = state.l5Stage;
        if (stage?.ready && stage.currentStepIndex === state.stepIndex && stage.stepPhase >= 1) {
          if (state.stepIndex >= activeRun().steps.length - 1) return stopPlayback();
          state.stepIndex += 1;
          clearStepSelection();
          renderActiveRun();
          syncUrlState();
        }
        state.dispatchFrame = requestAnimationFrame(tickHall);
      };
      state.dispatchFrame = requestAnimationFrame(tickHall);
      return;
    }
    if (isPlateCell() && supportsWebGL2() && !state.sceneUnavailable) {
      if (state.plateAnimFrame !== null) cancelAnimationFrame(state.plateAnimFrame);
      let last;
      const tickPlate = now => {
        state.plateAnimFrame = null;
        if (!state.playing || !isPlateCell()) return;
        if (state.sceneUnavailable) return startPlayTimer();
        const cur = activeRun();
        if (!cur?.steps?.length) return stopPlayback();
        // Play may be pressed before the assembly and its kinematics are ready.
        if (!state.platePlayer || state.platePlayerRunId !== cur.id) {
          last = undefined;
          state.plateAnimFrame = requestAnimationFrame(tickPlate);
          return;
        }
        if (state.platePhase >= 1) {
          if (state.stepIndex >= cur.steps.length - 1) {
            stopPlayback();
            return;
          }
          state.stepIndex += 1;
          clearStepSelection({ platePhase: 0 });
          renderActiveRun();
          syncUrlState();
        }
        const step = cur.steps[state.stepIndex];
        // Display time only. Leave time to see both handoffs within a single transfer.
        const durSec = step.mechanical_events?.some(ev => ev.kind === 'arm_pick_place')
          ? 4 : BASE_PLAY_INTERVAL_MS / 1000;
        const dt = Math.max(0, now - (last ?? now)) / 1000;
        last = now;
        state.platePhase = Math.min(1, state.platePhase + (dt * state.speed) / durSec);
        drawPlatePhase(cur, step);
        state.plateAnimFrame = requestAnimationFrame(tickPlate);
      };
      state.plateAnimFrame = requestAnimationFrame(tickPlate);
      return;
    }
    if (state.playTimer !== null) {
      window.clearInterval(state.playTimer);
    }
    const intervalMs = Math.round(BASE_PLAY_INTERVAL_MS / state.speed);
    state.playTimer = window.setInterval(() => {
      const cur = activeRun();
      if (!cur || state.stepIndex >= cur.steps.length - 1) {
        stopPlayback();
        return;
      }
      state.stepIndex += 1;
      clearStepSelection();
      renderActiveRun();
      syncUrlState();
    }, intervalMs);
  }

  function pausePlayback() {
    if (!state.playing) return;
    stopPlayback();
    if (isTimed()) syncUrlState();
  }

  function togglePlayback() {
    const run = activeRun();
    if (!run || !run.steps?.length) return;
    if (state.playing) return pausePlayback();
    if (isTimed()) {
      // At an intermediate receipt the next animation starts from this
      // endpoint. Only the final receipt restarts the entire route.
      if (state.dispatchPhase === 1 && state.stepIndex === run.steps.length - 1) {
        state.stepIndex = 0;
        state.dispatchPhase = 0;
        renderActiveRun();
        syncUrlState();
      }
    } else if (state.stepIndex >= run.steps.length - 1 && (!isPlateCell() || state.platePhase === 1)) {
      state.stepIndex = 0;
      clearStepSelection();
      renderActiveRun();
      syncUrlState();
    }
    if (isPlateCell() && state.platePhase === 1) state.platePhase = 0;
    state.playing = true;
    updatePlayButton();
    if (isL53DActive()) state.l5Stage?.setPlaying?.(true, state.speed);
    startPlayTimer();
  }

  function toggleSpeed() {
    state.speed = state.speed === 1 ? 2 : 1;
    if (els.speedBtn) {
      els.speedBtn.textContent = `${state.speed * (isTimed() ? DISPATCH_RATE : 1)}x`;
      els.speedBtn.classList.toggle('is-active', state.speed === 2);
      els.speedBtn.setAttribute('aria-pressed', String(state.speed === 2));
    }
    if (isL53DActive()) state.l5Stage?.setPlaying?.(state.playing, state.speed);
    if (state.playing && !isTimed() && state.plateAnimFrame === null) {
      startPlayTimer();
    }
  }

  function syncUrlState() {
    const params = new URLSearchParams();
    params.set('tab', state.activeTabId);
    if (hasStationMap() && allowsOriginalLayout() && !state.preferOriginal) {
      params.set('layout', 'map');
    }
    if (state.activeTabId !== 'scale_pool' || isRecordedHall()) {
      const safeView =
        state.activeDataView === 'lineage' && !isLineageTabSupported()
          ? DEFAULT_DATA_VIEW[state.activeTabId] || 'readings'
          : state.activeDataView;
      if (!isTimed()) params.set('view', safeView);
      params.set('step', String(state.stepIndex + 1));
      if (isTimed() && (!state.playing || preview) && state.dispatchPhase < 1) {
        params.set('t', state.loadStatus === 'ready' ? els.scrubber.value : '0');
      }
    }
    if (preview) return preview.setLink(params);
    const url = new URL(location.href);
    url.hash = `replay=${params.toString()}`;
    if (location.hash !== url.hash) history.replaceState(history.state, '', url);
  }

  function readHashState() {
    state.explicitViewFromHash = false;
    if (preview || !location.hash.startsWith('#replay=')) return false;
    const params = new URLSearchParams(location.hash.slice('#replay='.length));
    const layout = params.get('layout');
    const tab = params.get('tab');
    const validTabs = Object.keys(DEFAULT_DATA_VIEW);
    if (tab && validTabs.includes(tab)) state.activeTabId = tab;
    state.preferOriginal = allowsOriginalLayout() && layout !== 'map';
    state.l5Variant = 'adaptive';
    const view = params.get('view');
    const validViews = isLineageTabSupported()
      ? ['plate', 'readings', 'occupancy', 'lineage']
      : ['plate', 'readings', 'occupancy'];
    if (!isTimed() && view && validViews.includes(view)) {
      state.activeDataView = view;
      state.explicitViewFromHash = true;
    } else if (state.activeTabId in DEFAULT_DATA_VIEW) {
      state.activeDataView = DEFAULT_DATA_VIEW[state.activeTabId];
    }
    const step = Number.parseInt(params.get('step') || '', 10);
    if (Number.isInteger(step) && step >= 1) {
      state.stepIndex = step - 1;
    } else {
      state.stepIndex = 0;
    }
    return true;
  }

  async function fetchReplayJson(url, signal) {
    const response = await fetch(url, { cache: 'no-cache', signal });
    if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
    return response.json();
  }

  function validSteps(steps, expected, start, end) {
    return Array.isArray(steps) && steps.length > 0 && steps.length === expected &&
      steps.every((step, i) => step?.index === i && Number.isFinite(step[start]) &&
        Number.isFinite(step[end]) && step[start] <= step[end]);
  }

  async function ensureRunLoaded(runId, signal) {
    if (state.runsCache.has(runId)) return;
    const entry = state.manifest.runs[runId];
    if (!entry?.file) throw new Error('Missing replay entry');
    const data = await fetchReplayJson(entry.file, signal);
    if (signal.aborted) return;
    const validLanes = Array.isArray(data.lanes) && data.lanes.every((bar) => {
      const step = data.steps?.[bar.step_index];
      return step && Number.isInteger(bar.step_index) && bar.plate_id === step.plate_id &&
        Number.isFinite(bar.start) && Number.isFinite(bar.end) &&
        step.t_start <= bar.start && bar.start <= bar.end && bar.end <= step.t_end;
    });
    if (data.id !== runId || !validSteps(data.steps, entry.steps, 't_start', 't_end') ||
        !validLanes || !entry.verification || entry.verification !== data.fidelity?.status ||
        entry.success !== data.success || entry.seed !== data.seed) {
      throw new Error('Replay does not match manifest');
    }
    state.runsCache.set(runId, data);
  }

  async function ensureL5RecordedLoaded(signal) {
    const runId = currentTab().primary_run;
    if (state.l5RecordedData?.id === runId) return;
    const file = isTimed() ? `${runId}.json` : 'l5_sirna_lnp_recorded.json';
    const entry = state.manifest.runs[runId];
    const validScope = record => record?.physics_kernel_coupled === true;
    if (entry?.file !== 'data/public-replays/' + file || !validScope(entry)) {
      throw new Error('Missing hall recording');
    }
    let data = state.runsCache.get(runId);
    if (!data) {
      data = await fetchReplayJson(entry.file, signal);
      if (signal.aborted) return;
      if (data.id !== runId || !validScope(data) || data.provenance !== 'recorded' ||
          !entry.source_digest_sha256 || data.source_digest_sha256 !== entry.source_digest_sha256) {
        throw new Error('Invalid hall recording');
      }
      if (isOptics()) {
        if (!validSteps(data.steps, entry.steps, 't_start_s', 't_end_s') || !validOptics(data, entry)) {
          throw new Error('Invalid instrument recording');
        }
        data = { id: runId, variants: { optics: data } };
      } else if (!['adaptive', 'blind'].every(v => validSteps(data.variants?.[v]?.steps,
        entry.variants?.[v]?.steps, 't_start_s', 't_end_s'))) {
        throw new Error('Invalid hall variant');
      }
      state.runsCache.set(runId, data);
    }
    // Each recording owns its carrier set and overlays, even through a
    // detour to an ordinary replay while the previous stage is streaming.
    if (state.l5RecordedData) releaseHall();
    state.l5Unavailable = false;
    state.l5RecordedData = data;
  }

  function ensureL5NoteBar() {
    if (state.l5NoteBar || !els.layoutA) return state.l5NoteBar;
    const bar = document.createElement('p');
    bar.id = 'rs-l5-note-bar';
    bar.className = 'rs-l5-note-bar';
    bar.hidden = true;
    els.layoutA.parentElement.insertBefore(bar, els.layoutA.nextSibling);
    state.l5NoteBar = bar;
    return bar;
  }

  function registerHallDebug(stage) {
    const debugApi = {
      stage,
      getMetrics: () => stage.getMetrics(),
      getMotionSnapshot: () => stage.getMotionSnapshot(),
      getLoadState: () => stage.getLoadState(),
      waitUntilStreamComplete: () => stage.waitUntilStreamComplete(),
      setActiveCarrierType: (carrierType) => stage.setActiveCarrierType(carrierType),
      setCameraMode: (mode, opts) => stage.setCameraMode(mode, opts),
      setAutoCamera: (v) => stage.setAutoCamera(v),
      focusStation: (asset, opts) => stage.focusStation(asset, opts),
      focusCarriage: (island, opts) => stage.focusCarriage(island, opts),
      setPhase: (p, opts) => stage.setPhase(p, opts),
      setBgTime: (sec) => stage.setBgTime(sec),
      setFreeze: (v) => stage.setFreeze(v),
      selectView: (v) => selectDataView(v),
      setVariant: async (v) => {
        if (v !== 'adaptive' && v !== 'blind') return stage.getMetrics();
        state.l5Variant = v;
        state.stepIndex = 0;
        await stage.setVariant(v, { stepIndex: 0, immediate: true });
        renderActiveRun({ skip3dSync: true });
        return stage.getMetrics();
      },
      stepTo: async (idx, opts = {}) => {
        stopPlayback();
        const curVar = activeL5Variant();
        const maxIdx = Math.max(0, (curVar?.steps?.length || 1) - 1);
        state.stepIndex = Math.max(0, Math.min(maxIdx, idx));
        if (isTimed()) state.dispatchPhase = opts.phase ?? 1;
        state.selectedPlateId = null;
        state.selectedWellId = null;
        state.l5LoadToken += 1;
        renderActiveRun({ skip3dSync: true });
        const step = curVar?.steps?.[state.stepIndex];
        updateL5StageLocCapsule(step);
        stage.setLang(state.lang);
        await stage.applyStep(state.stepIndex, opts);
        return stage.getMotionSnapshot();
      },
      setLang: (lang) => {
        state.lang = lang === 'zh' ? 'zh' : 'en';
        renderActiveRun();
      },
    };
    window.__labdojoL5Debug = debugApi;
    window.l5Tab5Debug = debugApi;
  }

  function releaseHall() {
    const { l5Stage: stage, l5Canvas: canvas } = state;
    state.l5LoadToken++;
    state.l5InitPromise = null;
    state.l5Stage = null;
    state.l5Canvas = null;
    state.l5LostCanvas = null;
    for (const key of ['__labdojoL5Debug', 'l5Tab5Debug']) {
      if (window[key]?.stage === stage) delete window[key];
    }
    stage?.dispose();
    canvas?.remove();
  }

  function hallUnavailable(lostCanvas = null) {
    releaseHall();
    state.l5LostCanvas = lostCanvas;
    state.l5Unavailable = true;
    if (state.loadStatus === 'ready' && isRecordedHall()) renderActiveRun();
  }

  function ensureL5StageLoaded(recordedData) {
    if (!isL53DActive() || !els.panel3d) return Promise.resolve(null);
    if (state.l5InitPromise) return state.l5InitPromise;
    if (state.l5Stage?.ready) return Promise.resolve(state.l5Stage);

    state.l5ModulePromise ??= import('./l5_hall_replay.js');
    const pending = state.l5ModulePromise.then(async ({ L5HallReplayStage }) => {
      if (state.l5InitPromise !== pending || state.loadStatus !== 'ready' || !isL53DActive()) return null;
      const canvas = document.createElement('canvas');
      canvas.id = 'rs-l5-canvas';
      canvas.className = 'rs-3d-canvas';
      canvas.setAttribute('aria-label', 'LabDojo Foundry One 3D');
      els.panel3d.prepend(canvas);
      state.l5Canvas = canvas;
      canvas.addEventListener('webglcontextlost', event => {
        event.preventDefault();
        if (canvas === state.l5Canvas) hallUnavailable(canvas);
      });
      canvas.addEventListener('webglcontextrestored', () => {
        if (state.l5LostCanvas !== canvas) return;
        state.l5LostCanvas = null;
        state.l5Unavailable = false;
        if (state.loadStatus === 'ready' && isL53DActive()) renderActiveRun();
      });

      // The constructor mounts the overlay synchronously. A tab switch must
      // be able to hide both the controls and the canvas throughout streaming.
      const stage = new L5HallReplayStage(canvas, {
        overlayRoot: els.panel3d,
        showGuide: true,
        lang: state.lang,
      });
      state.l5Stage = stage;
      registerHallDebug(stage);
      await stage.init({
        assetsBaseUrl: 'models',
        replayData: recordedData,
        variantName: hallVariant(),
      });
      if (stage !== state.l5Stage || stage.disposed) return null;
      const visible = state.loadStatus === 'ready' && isL53DActive();
      if (stage.overlayWrap) stage.overlayWrap.hidden = !visible;
      stage.setPlaying(state.playing && visible, state.speed);
      stage.setFreeze(!stage.playing);
      return stage;
    }).catch(err => {
      if (state.l5InitPromise === pending) {
        console.warn('[replay-stage] Using compact replay because the hall could not load.', err);
        hallUnavailable();
      }
      return null;
    }).finally(() => {
      if (state.l5InitPromise === pending) state.l5InitPromise = null;
    });
    state.l5InitPromise = pending;
    return pending;
  }

  function updateL5StageLocCapsule(step) {
    if (!els.loc3d || !step) return;
    const loc = step.scene?.carrier_locations?.[step.carrier_id] || step.seat || step.device || '';
    const isQ = step.scene?.carrier_status?.[step.carrier_id] === 'quarantined';
    const dotColor = l5CarrierRouteColor(step.carrier_id, isQ);
    const tlBadge = formatL5TimeLapseBadge(step, state.lang, { compact: true });
    // The recorded location is the end of this step. During the illustrated
    // handoff, name the route instead of claiming the plate has arrived.
    const handoff = step.maglev_handoff;
    const destination = handoff ? `${handoff.src_island} → ${handoff.dst_island}` : loc;
    const baseText = step.carrier_id ? `${step.carrier_id} · ${destination}` : destination;
    els.loc3d.textContent = tlBadge ? `${baseText} · ${tlBadge}` : baseText;
    els.loc3d.style.setProperty('--rs-loc-dot', dotColor);
    els.loc3d.dataset.carrierColor = dotColor;
  }

  async function syncL5Hall3D(recordedData, variant, step) {
    if (!isL53DActive() || !recordedData || !variant || !step) return;
    const t = ui();
    const token = ++state.l5LoadToken;
    if (!state.l5Stage?.ready && els.status3d) {
      els.status3d.textContent = t.l5Loading;
    }
    const stage = await ensureL5StageLoaded(recordedData);
    const current = () => token === state.l5LoadToken && stage === state.l5Stage && isL53DActive();
    if (!stage || !current()) return;
    try {
      stage.setLang(state.lang);
      stage.setPlaying(state.playing, state.speed);
      if (stage.variantName !== hallVariant()) {
        await stage.setVariant(hallVariant(), { stepIndex: state.stepIndex, immediate: true });
      } else if (stage.currentStepIndex !== state.stepIndex) {
        await stage.applyStep(state.stepIndex, {
          immediate: reducedMotion.matches, phase: isTimed() ? state.dispatchPhase : null,
        });
      }
      if (!current()) return;
      if (isTimed()) drawDispatchPhase();
      stage.resize();
      if (els.status3d) els.status3d.textContent = t.l5Ready;
      if (els.reset3d) els.reset3d.disabled = false;
    } catch (err) {
      if (!current()) return;
      console.warn('[replay-stage] Could not display this hall step.', err);
      hallUnavailable();
    }
  }

  function layoutSignature(layout) {
    if (!layout) return '';
    const devices = Object.entries(layout.devices || {})
      .map(([k, v]) => `${k}:${v.asset}:${v.view?.model || ''}`)
      .sort()
      .join('|');
    return `${layout.id || ''}|${devices}`;
  }

  const stationMaps = {
    schedule_two_plates: 'plate_analysis_cell',
    device_fault_recovery: 'plate_analysis_cell',
    unknown_wide_range: 'plate_analysis_cell',
    serial_dilution: 'screening_cell',
  };

  function hasStationMap() {
    return Object.hasOwn(stationMaps, state.activeTabId);
  }

  function allowsOriginalLayout(tabId = state.activeTabId) {
    return tabId === 'serial_dilution';
  }

  function resetWorkcellView(scene) {
    const id = scene.assembly?.manifest.id;
    if (id && assemblyView[id]) frameWorkcell(scene, assemblyView[id]);
    else if (preview && state.activeTabId === 'serial_dilution') {
      // Look past the arm column so the deck and reader stay visible together.
      scene.fitDirection = [.68, .76, 1.18];
      frameWorkcell(scene, { pan: [0, -.07], distanceScale: .91 });
    } else scene.resetView();
  }

  function projectStation() {
    const { scene, stationPoint } = state;
    if (!stationPoint) return;
    scene.camera.updateMatrixWorld();
    const p = stationPoint.clone().project(scene.camera);
    els.pin.hidden = Math.abs(p.x) > 1 || Math.abs(p.y) > 1 || Math.abs(p.z) > 1;
    els.pin.style.left = `${50 + p.x * 50}%`;
    els.pin.style.top = `${50 - p.y * 50}%`;
  }

  // Map an observed destination, never an imagined arm trajectory or a substitute instrument.
  function markStation(scene, run, step) {
    const device = step.action === 'move_plate'
      ? step.scene?.plate_location?.split('.')[0] : step.device?.id;
    const deviceSpec = run.layout.devices[device];
    const asset = deviceSpec?.asset;
    if (!asset || asset === 'plate_mover') return;
    const model = scene.assembly.manifest.parts[asset]?.model;
    if (!model || model !== deviceSpec.view?.model) return;
    const group = scene.assembly.instances.get(asset)?.group;
    if (!group) return;
    const label = run.steps.find(s => s.device?.id === device)?.device;
    if (!label) return;
    const bounds = scene.bounds.clone().setFromObject(group);
    state.stationPoint = bounds.getCenter(scene.center.clone());
    state.stationPoint.y = bounds.max.y;
    els.pin.textContent = localized(label, state.lang);
    projectStation();
  }

  async function mountStationMap(scene, id) {
    const view = assemblyView[id];
    const result = await scene.showAssembly({ playback: view.kind, fit_direction: view.direction }, {
      fitMargin: view.fitMargin,
      build: async loader => {
        const { Assembly } = await import('./assembly.js');
        return loadWorkcellAssembly(Assembly, loader, id);
      },
    });
    if (result?.missing.length) throw new Error('Missing station map parts');
    if (result) await lightWorkcell(scene);
  }

  // A missing assembly belongs to its layout. Only a lost WebGL context
  // affects the whole canvas and must wait for webglcontextrestored.
  function clearWorkcellFailure() {
    if (!state.sceneUnavailable || state.sceneLost) return;
    state.sceneUnavailable = false;
    state.sceneModulePromise = null;
    state.mapLoad = null;
    state.mountedLayoutKey = null;
  }

  async function ensureSceneLoaded() {
    if (state.sceneUnavailable) return null;
    if (state.scene) return state.scene;
    if (!els.canvas3d) return null;
    try {
      state.sceneModulePromise ??= import('./scene.js');
      const { Scene } = await state.sceneModulePromise;
      if (state.sceneLost) return null;
      if (!state.scene) {
        state.scene = new Scene(els.canvas3d, { contactShadows: true, lighting: 'studio' });
        state.scene.setPlaybackActive(state.playing);
        state.scene.controls.addEventListener('change', projectStation);
        if (state.scene.lighting) {
          state.scene.lighting.tier ??= 2;
        }
      }
      return state.scene;
    } catch (err) {
      console.error('[replay-stage] Failed to initialize 3D module:', err);
      return null;
    }
  }

  async function sync3dWorkcell(run, step) {
    if (!run || !step || isRecordedHall()) return;
    const t = ui();
    const activePlateId = step.plate_id || Object.keys(step.plates || {})[0];
    const plateInfo = activePlateId ? step.plates?.[activePlateId] : null;
    if (els.loc3d) {
      const slot = plateInfo ? localized(plateInfo.location_label, state.lang) : '';
      els.loc3d.textContent = activePlateId && slot ? `${activePlateId} · ${slot}` : slot;
      els.loc3d.style.removeProperty('--rs-loc-dot');
      delete els.loc3d.dataset.carrierColor;
    }

    if (state.sceneUnavailable || !supportsWebGL2()) return;

    const token = ++state.sceneLoadToken;
    const map = hasStationMap() && !(allowsOriginalLayout() && state.preferOriginal);
    const sig = map ? stationMaps[state.activeTabId] : layoutSignature(run.layout);
    const usePlatePlayer = sig === 'plate_analysis_cell';
    if (!usePlatePlayer) releasePlatePlayer();
    const needsMount = state.mountedLayoutKey !== sig;
    if (needsMount) {
      els.canvas3d.hidden = true;
      els.reset3d.disabled = true;
    }
    if (needsMount && els.status3d) {
      els.status3d.textContent = t.loading3d;
    }

    const scene = await ensureSceneLoaded();
    if (token !== state.sceneLoadToken) return;
    if (!scene) {
      state.sceneUnavailable = true;
      updateVisibilityChrome();
      return;
    }
    if (els.fallback3d) els.fallback3d.hidden = true;

    try {
      if (needsMount) {
        state.mountedLayoutKey = null;
        if (map) {
          // Scrubbing within a map shares a load. Switching layouts supersedes it.
          if (state.mapLoad?.id !== sig) {
            scene.clear();
            state.mapLoad = { id: sig, ready: mountStationMap(scene, sig) };
          }
          await state.mapLoad.ready;
          if (token !== state.sceneLoadToken) return;
          state.mapLoad = null;
        } else {
          state.mapLoad = null;
          scene.clear();
          await scene.showWorkcell(run.layout, { state: step.scene });
          if (token !== state.sceneLoadToken) return;
          await lightWorkcell(scene);
        }
        if (token !== state.sceneLoadToken) return;
        state.mountedLayoutKey = sig;
        if (scene.grid) scene.grid.visible = false;
        if (!map) scene.setOtherPlates(step.scene?.other_plates || {});
      } else if (!map) {
        scene.setState(step.scene, { immediate: reducedMotion.matches });
        scene.setOtherPlates(step.scene?.other_plates || {});
        scene.drawSoon?.();
      }
      if (usePlatePlayer && (!state.platePlayer || state.platePlayerRunId !== run.id || state.platePlayer.assembly !== scene.assembly)) {
        releasePlatePlayer();
        const { PlateAnalysisPlayer } = await import('./plate_analysis_player.js');
        if (token !== state.sceneLoadToken || stationMaps[state.activeTabId] !== 'plate_analysis_cell') return;
        const player = new PlateAnalysisPlayer();
        state.platePlayer = player;
        await player.bind(scene, run, {
          overlayRoot: els.panel3d,
          onResetWide: () => resetWorkcellView(scene),
          zh: state.lang === 'zh',
        });
        if (token !== state.sceneLoadToken || player !== state.platePlayer) return;
        state.platePlayerRunId = run.id;
      }
      // A hidden canvas reports zero dimensions. Measure after revealing it so the
      // initial frame uses the same projection as Reset, even after a tab switch.
      const reveal = els.canvas3d.hidden;
      els.canvas3d.hidden = false;
      if (needsMount || reveal) {
        const refit = needsMount || scene.isDefaultView();
        scene.resize();
        if (refit) resetWorkcellView(scene);
      }
      if (usePlatePlayer && state.platePlayer) {
        state.stationPoint = null;
        if (els.pin) els.pin.hidden = true;
        state.platePlayer.setLang(state.lang === 'zh');
        drawPlatePhase(run, step);
      } else if (map) {
        markStation(scene, run, step);
      }
      if (els.status3d) els.status3d.textContent = t.ready3d;
      if (els.reset3d) els.reset3d.disabled = false;
    } catch (err) {
      if (token !== state.sceneLoadToken) return;
      state.mapLoad = null;
      releasePlatePlayer();
      console.error('[replay-stage] Failed to render 3D workcell:', err);
      state.sceneUnavailable = true;
      updateVisibilityChrome();
      if (els.status3d) els.status3d.textContent = '';
    }
  }

  function completedReadsUpToCurrent(run) {
    const out = [];
    const seen = new Set();
    const limit = Math.min(state.stepIndex, (run?.steps?.length || 1) - 1);
    for (let i = 0; i <= limit; i++) {
      for (const rd of run?.steps?.[i]?.reads || []) {
        if (!rd || !rd.job_id || seen.has(rd.job_id)) continue;
        seen.add(rd.job_id);
        out.push(rd);
      }
    }
    return out;
  }

  function latestReadMapAtStep(run, _step, plateId) {
    const map = new Map();
    for (const rd of completedReadsUpToCurrent(run)) {
      if (plateId && rd.plate_id && rd.plate_id !== plateId) continue;
      for (const m of rd.measurements || []) {
        if (!m?.well) continue;
        map.set(m.well, {
          value: m.value,
          unit: m.unit,
          mode: rd.mode,
          job_id: rd.job_id,
          status: m.status,
        });
      }
    }
    return map;
  }

  function renderPlateView(run, step) {
    const container = els.panelPlate;
    if (!container || !run || !step) return;
    const t = ui();
    const plates = step.plates || {};
    const pOrder = plateKeyOrder(plates, step.plate_id);
    if (!pOrder.length) {
      container.textContent = '';
      return;
    }
    if (!state.selectedPlateId || !pOrder.includes(state.selectedPlateId)) {
      state.selectedPlateId = pOrder[0];
    }
    const pid = state.selectedPlateId;
    const pData = plates[pid] || { wells: {}, sealed: false, location_label: {} };
    const wells = pData.wells || {};
    const active = step.active_wells || { sources: [], targets: [], read: [] };
    const isStepPlate = !step.plate_id || step.plate_id === pid;
    const srcSet = new Set(isStepPlate ? active.sources || [] : []);
    const tgtSet = new Set(isStepPlate ? active.targets || [] : []);
    const rdSet = new Set(isStepPlate ? active.read || [] : []);
    const readMap = latestReadMapAtStep(run, step, pid);

    let maxVol = 200;
    for (const info of Object.values(wells)) {
      if (info?.nominal_ul > maxVol) maxVol = info.nominal_ul;
    }

    const plateSwitchHtml =
      pOrder.length > 1
        ? `<div class="rs-plate-switch" role="group" aria-label="${escapeHtml(t.plateSelect)}">
            ${pOrder
              .map(
                (id) =>
                  `<button type="button" class="rs-chip-btn${id === pid ? ' is-active' : ''}" data-rs-plate="${escapeHtml(id)}" aria-pressed="${String(id === pid)}">${escapeHtml(id)}</button>`
              )
              .join('')}
           </div>`
        : `<span class="rs-plate-id-pill">${escapeHtml(pid)}</span>`;

    const sealBadge = pData.sealed
      ? `<span class="rs-seal-badge is-sealed">${escapeHtml(t.plateSealed)}</span>`
      : `<span class="rs-seal-badge">${escapeHtml(t.plateOpen)}</span>`;

    const locText = localized(pData.location_label, state.lang);

    let gridHtml = '<div class="rs-well-grid" role="grid" aria-label="96-well plate">';
    gridHtml += '<span class="rs-well-corner" aria-hidden="true"></span>';
    for (const c of COLS) {
      gridHtml += `<span class="rs-well-col-hdr" aria-hidden="true">${c}</span>`;
    }
    for (const r of ROWS) {
      gridHtml += `<span class="rs-well-row-hdr" aria-hidden="true">${r}</span>`;
      for (const c of COLS) {
        const wid = `${r}${c}`;
        const nom = wells[wid]?.nominal_ul || 0;
        const fillPct = nom > 0 ? Math.max(18, Math.min(100, Math.round((nom / maxVol) * 100))) : 0;
        const cls = ['rs-well-cell'];
        if (nom > 0) cls.push('has-liquid');
        if (srcSet.has(wid)) cls.push('is-source');
        if (tgtSet.has(wid)) cls.push('is-target');
        if (rdSet.has(wid)) cls.push('is-read');
        if (readMap.has(wid)) cls.push('has-readout');
        if (state.selectedWellId === wid) cls.push('is-selected');
        const label = `${wid}: ${nom > 0 ? `${nom} uL` : 'empty'}`;
        gridHtml += `<button type="button" class="${cls.join(' ')}" data-rs-well="${wid}" title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}" style="--fill:${fillPct}%"><span class="rs-well-fill" aria-hidden="true"></span><span class="rs-well-dot" aria-hidden="true"></span></button>`;
      }
    }
    gridHtml += '</div>';

    let readoutHtml = `<p class="rs-well-inspector-empty">${escapeHtml(t.wellEmpty)}</p>`;
    if (state.selectedWellId) {
      const wid = state.selectedWellId;
      const nom = wells[wid]?.nominal_ul;
      const rd = readMap.get(wid);
      const nomStr = nom ? `${nom} uL` : '0 uL';
      const rdStr = rd ? `${rd.value} ${rd.unit} (${rd.job_id})` : t.wellNone;
      readoutHtml = `
        <div class="rs-well-inspector-data">
          <strong>${escapeHtml(pid)} · ${escapeHtml(wid)}</strong>
          <span>${escapeHtml(t.wellNominal)}: <code>${escapeHtml(nomStr)}</code></span>
          <span>${escapeHtml(t.wellRead)}: <code>${escapeHtml(rdStr)}</code></span>
        </div>
      `;
    }

    container.innerHTML = `
      <div class="rs-plate-head">
        <div class="rs-plate-head-left">
          ${plateSwitchHtml}
          <span class="rs-plate-loc">${escapeHtml(locText)}</span>
          ${sealBadge}
        </div>
        <div class="rs-plate-legend" aria-hidden="true">
          <span><i class="rs-lg-fill"></i>${escapeHtml(t.legendFill)}</span>
          <span><i class="rs-lg-src"></i>${escapeHtml(t.legendSource)}</span>
          <span><i class="rs-lg-tgt"></i>${escapeHtml(t.legendTarget)}</span>
          <span><i class="rs-lg-rd"></i>${escapeHtml(t.legendRead)}</span>
        </div>
      </div>
      ${gridHtml}
      <div class="rs-well-inspector" aria-live="polite">${readoutHtml}</div>
    `;

    container.querySelectorAll('[data-rs-plate]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedPlateId = btn.getAttribute('data-rs-plate');
        state.selectedWellId = null;
        renderPlateView(run, step);
      });
    });
    container.querySelectorAll('[data-rs-well]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedWellId = btn.getAttribute('data-rs-well');
        renderPlateView(run, step);
      });
    });
  }

  function renderReadingsView(run, step) {
    const container = els.panelReadings;
    if (!container || !run || !step) return;
    const t = ui();
    const available = completedReadsUpToCurrent(run);

    if (!available.length) {
      const firstReadIdx = run.steps.findIndex((s) => (s.reads || []).length > 0);
      container.innerHTML = `
        <div class="rs-empty-panel">
          <p>${escapeHtml(t.noReadsYet)}</p>
          ${
            firstReadIdx >= 0
              ? `<button type="button" class="rs-action-pill" data-rs-jump="${firstReadIdx}">${escapeHtml(t.jumpFirstRead)} (${firstReadIdx + 1}/${run.steps.length})</button>`
              : ''
          }
        </div>
      `;
      const jumpBtn = container.querySelector('[data-rs-jump]');
      if (jumpBtn) {
        jumpBtn.addEventListener('click', () => {
          stopPlayback();
          state.stepIndex = Number(jumpBtn.getAttribute('data-rs-jump'));
          state.selectedReadJobId = null;
          renderActiveRun();
          syncUrlState();
        });
      }
      return;
    }

    const currentJob =
      available.find((r) => r.job_id === state.selectedReadJobId) || available[available.length - 1];
    state.selectedReadJobId = currentJob.job_id;

    const measurements = (currentJob.measurements || []).filter((m) => typeof m.value === 'number');
    const isFluor = currentJob.mode === 'fluorescence';
    const unit = isFluor ? 'RFU' : 'OD';
    const maxRaw = Math.max(...measurements.map((m) => m.value), isFluor ? 1000 : 1.0);
    const yMax = isFluor
      ? Math.ceil((maxRaw * 1.15) / 1000) * 1000
      : Math.max(1.0, Math.min(4.2, Math.ceil(maxRaw * 1.15 * 2) / 2));
    const hasSat = !isFluor && measurements.some((m) => m.value >= 3.99);

    const W = 680;
    const H = 200;
    const padL = 56;
    const padR = 18;
    const padT = 20;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const n = Math.max(1, measurements.length);
    const slotW = plotW / n;
    const barW = Math.min(42, Math.max(16, slotW * 0.54));

    const ticks = [0, 0.25, 0.5, 0.75, 1].map((frac) => {
      const val = yMax * frac;
      const y = padT + plotH * (1 - frac);
      const label = isFluor ? (val >= 1000 ? `${Math.round(val / 1000)}k` : `${Math.round(val)}`) : val.toFixed(1);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#dce3ee" stroke-dasharray="${frac === 0 ? 'none' : '3 3'}"/>
        <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#5b667a" font-size="11">${label}</text>`;
    });

    const satLine = hasSat
      ? (() => {
          const sy = padT + plotH * (1 - Math.min(1, 4.0 / yMax));
          return `<line x1="${padL}" y1="${sy.toFixed(1)}" x2="${W - padR}" y2="${sy.toFixed(1)}" stroke="#c94032" stroke-width="1.5" stroke-dasharray="5 3"/>
            <text x="${W - padR}" y="${(sy - 5).toFixed(1)}" text-anchor="end" fill="#b43123" font-size="11" font-weight="600">4.0 OD limit</text>`;
        })()
      : '';

    const bars = measurements
      .map((m, idx) => {
        const x = padL + idx * slotW + (slotW - barW) / 2;
        const frac = Math.max(0, Math.min(1, m.value / yMax));
        const bh = Math.max(2, frac * plotH);
        const y = padT + plotH - bh;
        const sat = !isFluor && m.value >= 3.99;
        const fill = sat ? '#c94032' : isFluor ? '#1f7a68' : '#3d5fa3';
        const valText = isFluor
          ? m.value >= 1000
            ? `${(m.value / 1000).toFixed(1)}k`
            : m.value.toFixed(0)
          : m.value.toFixed(3);
        return `
          <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}" opacity="0.92">
            <title>${escapeHtml(m.well)}: ${m.value} ${unit}</title>
          </rect>
          <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" text-anchor="middle" fill="${sat ? '#a92c1e' : '#1b2434'}" font-size="10.5" font-weight="600">${valText}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${H - padB + 16}" text-anchor="middle" fill="#3a4558" font-size="11.5" font-weight="600">${escapeHtml(m.well)}</text>
        `;
      })
      .join('');

    const jobTabs =
      available.length > 1
        ? `<div class="rs-read-jobs" role="group">
            ${available
              .map(
                (r) =>
                  `<button type="button" class="rs-chip-btn${r.job_id === currentJob.job_id ? ' is-active' : ''}" data-rs-job="${escapeHtml(r.job_id)}" aria-pressed="${String(r.job_id === currentJob.job_id)}">${escapeHtml(r.job_id)}${r.mode === 'fluorescence' ? ' (RFU)' : ' (OD)'}</button>`
              )
              .join('')}
           </div>`
        : '';

    const chips = measurements
      .map((m) => {
        const sat = !isFluor && m.value >= 3.99;
        const formatted = isFluor ? m.value.toLocaleString('en-US', { maximumFractionDigits: 1 }) : m.value.toFixed(4);
        return `<span class="rs-val-chip${sat ? ' is-sat' : ''}"><strong>${escapeHtml(m.well)}</strong> <code>${formatted} ${unit}</code></span>`;
      })
      .join('');

    container.innerHTML = `
      <div class="rs-reads-head">
        <div>
          <p class="rs-reads-caption">${escapeHtml(t.readsCaption(currentJob))}</p>
          ${hasSat ? `<p class="rs-reads-sat">${escapeHtml(t.saturatedNote)}</p>` : ''}
        </div>
        ${jobTabs}
      </div>
      <div class="rs-chart-box">
        <svg viewBox="0 0 ${W} ${H}" class="rs-reads-svg" role="img" aria-label="${escapeHtml(t.readsCaption(currentJob))}">
          ${ticks.join('')}
          <text x="14" y="${padT + plotH / 2}" text-anchor="middle" fill="#495468" font-size="11" font-weight="600" transform="rotate(-90 14 ${padT + plotH / 2})">${unit}</text>
          ${satLine}
          ${bars}
        </svg>
      </div>
      <div class="rs-val-chips">${chips}</div>
    `;

    container.querySelectorAll('[data-rs-job]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedReadJobId = btn.getAttribute('data-rs-job');
        renderReadingsView(run, step);
      });
    });
  }

  // A single pixel can span several short transfers. Preserve event times and
  // stagger their targets vertically instead of letting later bars cover them.
  function packOccupancyTargets(panel) {
    for (const track of panel.querySelectorAll('.rs-event-track')) {
      const width = track.clientWidth;
      if (!width) continue;
      const occupied = [];
      const height = width < 390 ? 28 : 24;
      for (const button of track.querySelectorAll('.rs-gantt-bar')) {
        const start = Number(button.dataset.from) * width;
        const end = Number(button.dataset.until) * width;
        const w = Math.max(height, end - start);
        const x = Math.max(0, Math.min(width - w, (start + end - w) / 2));
        let row = occupied.findIndex(right => right + 2 <= x);
        if (row === -1) row = occupied.length;
        occupied[row] = x + w;
        Object.assign(button.style, {
          left: `${x}px`, width: `${w}px`, top: `${row * height + 2}px`, height: `${height}px`,
        });
        const mark = button.firstElementChild;
        const extent = Math.max(3, end - start);
        // The visible interval is positioned relative to its larger hit target.
        mark.style.left = `${Math.max(0, Math.min(w - extent, (start + end - extent) / 2 - x))}px`;
        mark.style.width = `${extent}px`;
      }
      track.style.height = `${height * occupied.length + 6}px`;
    }
  }

  let occupancyWidth = 0;
  if (els.panelOccupancy && typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(([entry]) => {
      if (occupancyWidth !== entry.contentRect.width) {
        occupancyWidth = entry.contentRect.width;
        packOccupancyTargets(els.panelOccupancy);
      }
    }).observe(els.panelOccupancy);
  }

  function renderOccupancyView(run, step) {
    const container = els.panelOccupancy;
    if (!container || !run || !step) return;
    const t = ui();
    const lanes = run.lanes || [];
    if (!lanes.length) {
      container.innerHTML = `<div class="rs-empty-panel"><p>${escapeHtml(t.occEmpty)}</p></div>`;
      return;
    }

    const totalT = Math.max(
      1,
      ...lanes.map((l) => Number(l.end || 0)),
      ...run.steps.map((s) => Number(s.t_end || 0))
    );

    const rowMap = new Map();
    for (const lane of lanes) {
      const key = localized(lane.lane, state.lang);
      if (!rowMap.has(key)) rowMap.set(key, []);
      rowMap.get(key).push(lane);
    }

    const playheadPct = Math.max(0, Math.min(100, (Number(step.t_end || 0) / totalT) * 100));
    const rowsHtml = Array.from(rowMap.entries())
      .map(([rowName, items]) => {
        const bars = items
          .map((item) => {
            const targetIdx = item.step_index;
            const current = targetIdx === state.stepIndex;
            const cls = [
              'rs-gantt-bar',
              targetIdx > state.stepIndex ? 'is-future' : item.plate_id === 'P2' ? 'is-p2' : 'is-p1',
              targetIdx <= state.stepIndex && item.failed ? 'is-failed' : '',
              current ? 'is-current' : '',
            ].filter(Boolean).join(' ');
            const tip = `#${targetIdx + 1} · ${rowName}${item.plate_id ? ` (${item.plate_id})` : ''} · ${t.stepWindow(item.start, item.end)}`;
            return `<button type="button" class="${cls}" data-from="${item.start / totalT}" data-until="${item.end / totalT}"
              data-rs-step="${targetIdx}" aria-current="${current ? 'step' : 'false'}" title="${escapeHtml(tip)}" aria-label="${escapeHtml(tip)}">
              <span>${targetIdx <= state.stepIndex && item.plate_id && item.end - item.start > totalT * 0.09 ? escapeHtml(item.plate_id) : ''}</span>
            </button>`;
          })
          .join('');
        return `
          <div class="rs-gantt-row">
            <span class="rs-gantt-label">${escapeHtml(rowName)}</span>
            <div class="rs-gantt-track rs-event-track">
              ${bars}
              <span class="rs-gantt-playhead" style="left:${playheadPct.toFixed(2)}%" aria-hidden="true"></span>
            </div>
          </div>
        `;
      })
      .join('');

    const axisTicks = [0, 0.25, 0.5, 0.75, 1]
      .map((f) => `<span>${formatSeconds(totalT * f)}</span>`)
      .join('');

    container.innerHTML = `
      <p class="rs-occ-hint">${escapeHtml(t.occHint)}</p>
      <div class="rs-gantt">
        ${rowsHtml}
        <div class="rs-gantt-axis">
          <span class="rs-gantt-label" aria-hidden="true"></span>
          <div class="rs-gantt-ticks">${axisTicks}</div>
        </div>
      </div>
    `;

    packOccupancyTargets(container);
    container.querySelectorAll('[data-rs-step]').forEach((btn) => {
      btn.addEventListener('click', () => {
        stopPlayback();
        state.stepIndex = Number(btn.getAttribute('data-rs-step'));
        clearStepSelection();
        renderActiveRun();
        syncUrlState();
        container.querySelector(`[data-rs-step="${state.stepIndex}"]`)?.focus({ preventScroll: true });
      });
    });
  }

  function renderLineageView(run, _step, { restoreFocus = null } = {}) {
    const container = els.panelLineage;
    if (!container || !run || !isLineageTabSupported()) return;
    const res = renderSampleLineagePanel(container, {
      run,
      stepIndex: state.stepIndex,
      lang: state.lang,
      selectedPlateId: state.lineagePlateId,
      selectedWellId: state.lineageWellId,
      restoreFocus,
      onSelectPlate: (pid) => {
        state.lineagePlateId = pid;
        state.lineageWellId = null;
        renderLineageView(run, _step);
      },
      onSelectWell: (wid, focusMeta) => {
        state.lineagePlateId = res.plateId;
        state.lineageWellId = wid;
        renderLineageView(run, _step, { restoreFocus: focusMeta });
      },
      onJumpStep: (targetIdx) => {
        stopPlayback();
        state.stepIndex = Math.max(0, Math.min(run.steps.length - 1, targetIdx));
        state.selectedReadJobId = null;
        state.selectedPlateId = null;
        state.selectedWellId = null;
        renderActiveRun();
        syncUrlState();
      },
    });
    // Follow the current plate unless the visitor explicitly pinned one.
    state.lineageWellId = res.wellId;
  }

  function renderScalePoolView(tab) {
    const t = ui();
    if (els.sourceBadge) {
      setBrandText(els.sourceBadge, t.sourceBadgeScale);
    }
    const zones = Array.isArray(tab?.zones) ? tab.zones : [];
    if (!els.panelScale || !zones.length) return;

    const zoneCount = zones.length;
    const shownCount = zones.reduce((sum, z) => sum + ((z.instruments || []).length), 0);
    const catalogTotal =
      Number(tab?.catalog_process_total) ||
      zones.reduce((sum, z) => sum + (Number(z.catalog_count) || (z.instruments || []).length), 0);

    const zonesHtml = zones
      .map((zone) => {
        const cards = (zone.instruments || [])
          .map(
            (inst) => `
            <div class="rs-pool-card">
              <img src="${escapeHtml(inst.image)}" alt="${escapeHtml(inst.name)}" width="120" height="90" loading="eager" decoding="sync">
              <div class="rs-pool-card-text">
                <strong>${escapeHtml(inst.name)}</strong>
                <span>${escapeHtml(localized(inst.note, state.lang))}</span>
              </div>
            </div>
          `
          )
          .join('');
        return `
          <section class="rs-zone-box">
            <h3>${escapeHtml(localized(zone.title, state.lang))}</h3>
            <div class="rs-pool-grid">${cards}</div>
          </section>
        `;
      })
      .join('');

    els.panelScale.innerHTML = `
      <div class="rs-scale-top">
        <div class="rs-scale-banner">
          <p class="rs-scale-kicker"></p>
          <p class="rs-scale-desc">${escapeHtml(t.scaleBannerBody(zoneCount, shownCount, catalogTotal))}</p>
        </div>
        <div class="rs-scale-boundary">
          <span class="rs-callout-label">${escapeHtml(t.scaleBoundaryLabel)}</span>
          <p class="rs-callout-text">${escapeHtml(t.scaleBoundaryBody)}</p>
          <div class="rs-scale-chips">
            <span>${escapeHtml(t.scaleMetric1(zoneCount))}</span>
            <span>${escapeHtml(t.scaleMetric2(shownCount, catalogTotal))}</span>
            <span>${escapeHtml(t.scaleMetric3)}</span>
          </div>
        </div>
      </div>
      <div class="rs-zones-grid">${zonesHtml}</div>
      <p class="rs-l5-note-bar">${escapeHtml(t.l5EngNote)}</p>
    `;
    setBrandText(els.panelScale.querySelector('.rs-scale-kicker'), t.scaleBannerTitle);
    els.panelScale.querySelectorAll('.rs-pool-card img').forEach((img) => {
      if (typeof img.decode === 'function') {
        img.decode().catch(() => {});
      }
    });
  }

  function resultLabel(run) {
    const t = ui();
    if (run.fidelity?.status === 'missing_estimate') return t.missingEstimate;
    if (run.fidelity?.status === 'mismatch') return t.mismatch;
    if (run.fidelity?.status !== 'matched' || !Number.isFinite(run.score)) return t.unverified;
    return run.success ? t.verdictPass(run.score) : t.verdictFail(run.score);
  }

  const isTransfer = s => Boolean(s.maglev_handoff) || s.action === 'move_plate';
  const isInstrumentStep = s => !isTransfer(s) && s.actor !== 'agent' &&
    !['wait', 'recover_device', 'device_command'].includes(s.action);

  function renderFindingCard(run, step) {
    const t = ui();
    const nSteps = run.steps.length;
    const isLast = state.stepIndex === nSteps - 1;

    if (els.sideStep) els.sideStep.textContent = t.stepOf(state.stepIndex + 1, nSteps);
    if (els.sideTime) els.sideTime.textContent = t.stepWindow(step.t_start, step.t_end);

    if (els.sideRole) {
      let roleKey = 'roleInstrument';
      let roleTag = 'instrument';
      if (step.status === 'failed') {
        roleKey = 'roleFault';
        roleTag = 'fault';
      } else if (step.action === 'move_plate') {
        roleKey = 'l5RoleTransport';
        roleTag = 'transport';
      } else if (step.decision || step.role === 'agent') {
        roleKey = 'roleAgent';
        roleTag = 'agent';
      } else if (step.action === 'wait') {
        roleKey = 'roleScheduler';
        roleTag = 'scheduler';
      }
      els.sideRole.textContent = t[roleKey];
      els.sideRole.dataset.role = roleTag;
    }

    if (els.sidePlate) {
      if (step.plate_id) {
        els.sidePlate.textContent = step.plate_id;
        els.sidePlate.dataset.plate = step.plate_id === 'P2' ? 'p2' : 'p1';
        els.sidePlate.hidden = false;
      } else {
        els.sidePlate.hidden = true;
      }
    }

    if (els.sideDevice) els.sideDevice.textContent = localized(step.device, state.lang);
    if (els.sideTimeLapse) {
      els.sideTimeLapse.textContent = '';
      els.sideTimeLapse.hidden = true;
    }
    if (els.sideTitle) els.sideTitle.textContent = localized(step.title, state.lang);
    if (els.sideSummary) els.sideSummary.textContent = localized(step.summary, state.lang);

    if (els.sideCallout && els.sideCalloutLabel && els.sideCalloutText) {
      if (isLast && run.fidelity?.status !== 'matched') {
        els.sideCallout.dataset.kind = 'limited';
        els.sideCalloutLabel.textContent = resultLabel(run);
        els.sideCalloutText.textContent = localized(run.outcome_note, state.lang);
      } else if (step.decision) {
        els.sideCallout.dataset.kind = 'decision';
        els.sideCalloutLabel.textContent = localized(step.decision.badge, state.lang) || t.tagDecision;
        els.sideCalloutText.textContent = localized(step.decision.text, state.lang);
      } else if (step.status === 'failed') {
        els.sideCallout.dataset.kind = 'fault';
        els.sideCalloutLabel.textContent = t.faultAlertLabel;
        els.sideCalloutText.textContent = state.lang === 'zh'
          ? '本次操作未完成。公开故障码为 ' + step.reason + '，可在下方展开回执核对。'
          : 'The operation did not finish. See the receipt below for fault code ' + step.reason + '.';
      } else if (isLast) {
        els.sideCallout.dataset.kind = run.success ? 'pass' : 'fail';
        els.sideCalloutLabel.textContent = run.success ? t.outcomePassLabel : t.outcomeFailLabel;
        els.sideCalloutText.textContent = localized(run.outcome_note, state.lang);
      } else {
        els.sideCallout.dataset.kind = 'goal';
        els.sideCalloutLabel.textContent = t.goalLabel;
        els.sideCalloutText.textContent = localized(run.goal, state.lang);
      }
    }
  }

  function renderTraceList(run, current, hall = null) {
    const t = ui();
    const zh = state.lang === 'zh';
    const cmdScopeKey = `${state.activeTabId}:${hall ? state.l5Variant : (run.id || 'adaptive')}:${current.index}`;
    if (state.traceCmdScopeKey !== cmdScopeKey) {
      state.traceCmdScopeKey = cmdScopeKey;
      state.expandedCmdStep = null;
      state.expandedReceiptStep = null;
    }
    const important = s => hall
      ? s.decision || s.readings?.length || s.step === run.steps.length
      : isTurningStep(run, s);
    const sets = { all: run.steps, instrument: run.steps.filter(isInstrumentStep), turning: run.steps.filter(important) };
    const total = run.steps.length;
    els.traceHeading.textContent = t.traceHeading;
    els.traceCount.textContent = `${current.index + 1} / ${total}`;
    els.traceFilterBtns.forEach(btn => {
      const mode = btn.dataset.rsFilter;
      const on = mode === state.traceFilter;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', String(on));
      btn.textContent = mode === 'turning' ? t.filterTurning(sets.turning.length)
        : mode === 'instrument' ? (zh ? `仅仪器 ${sets.instrument.length}` : `Instruments (${sets.instrument.length})`)
        : t.filterAll(total);
    });
    const multi = hall || Object.keys(run.initial_plates || {}).length > 1;
    const matches = sets[state.traceFilter];
    const pinned = !matches.includes(current);
    const items = pinned ? [...matches, current] : matches;
    const titleFor = s => localized(s.title, state.lang);
    els.traceList.innerHTML = items.map(s => {
      const i = s.index;
      const future = i > current.index;
      const selected = i === current.index;
      const failed = s.status === 'failed';
      const chip = failed ? 'fault' : s.decision ? 'decision' : important(s) ? 'milestone' : '';
      const tag = failed ? t.tagFault : s.decision
        ? localized(s.decision.badge, state.lang) || t.tagDecision : t.tagMilestone;
      const id = s.carrier_id || s.plate_id;
      const held = s.scene?.carrier_status?.[id] === 'quarantined';
      const color = hall ? l5CarrierTagVariant(id, held) : id === 'P2' ? 'p2' : 'p1';
      const badge = multi && id
        ? `<span class="rs-plate-tag" data-plate="${color}">${escapeHtml(id)}</span>` : '';
      const dev = hall ? hallActor(hall, s) : localized(s.device, state.lang);
      const tagHtml = chip ? `<span class="rs-trace-tag is-${chip}">${escapeHtml(tag)}</span>` : '';
      const cls = ['rs-trace-item', future && 'is-future', selected && 'is-active', isTransfer(s) && 'is-transfer', chip && 'is-' + chip];
      return `<li class="${cls.filter(Boolean).join(' ')}" data-rs-trace-idx="${i}">
        <span class="rs-trace-dot" aria-hidden="true"></span>
        <div class="rs-trace-entry">
          <button type="button" class="rs-trace-btn" data-rs-step="${i}" aria-current="${selected ? 'step' : 'false'}">
            <span class="rs-trace-title">${selected && pinned ? (zh ? '当前步骤 · ' : 'Current · ') : ''}${i+1}. ${escapeHtml(titleFor(s))}</span>
            <span class="rs-trace-meta">${badge}<span class="rs-trace-dev">${escapeHtml(dev)}</span>${tagHtml}</span>
          </button>
        </div>
      </li>`;
    }).join('');
    els.traceList.querySelectorAll('[data-rs-step]').forEach(btn => {
      btn.addEventListener('click', () => {
        stopPlayback();
        const next = Number(btn.dataset.rsStep);
        if (next === state.stepIndex) return;
        state.stepIndex = next;
        clearStepSelection();
        renderActiveRun();
        syncUrlState();
        els.traceList.querySelector('[aria-current="step"]')?.focus({preventScroll:true});
      });
    });
    const active = els.traceList.querySelector('.is-active');
    const command = els.currentCommand;
    command.replaceChildren();
    if (active) {
      const cmds = stepCliCommands(current);
      const raw = JSON.stringify(publicReceiptProjection(current), null, 2);
      const wells = formatActiveWells(current.active_wells);
      const detailItems = current.details?.[state.lang] || current.details?.en || [];
      const parts = (run.lanes || []).filter(l => l.step_index === current.index);
      if (parts.length > 1) {
        const group = document.createElement('p');
        group.className = 'rs-call-context';
        group.textContent = parts.map(l =>
          `${localized(l.lane, state.lang)} ${formatSeconds(l.end - l.start)}`
        ).join(' → ');
        command.append(group);
      }
      if (detailItems.length || wells) {
        const detailBox = document.createElement('div');
        detailBox.className = 'rs-step-details';
        detailBox.innerHTML = `
          ${detailItems.length ? '<ul class="rs-cli-bullets">' + detailItems.map(line =>
            '<li>' + escapeHtml(line) + '</li>').join('') + '</ul>' : ''}
          ${wells ? '<p class="rs-cli-wells"><strong>' + escapeHtml(t.detailsWells) +
            '</strong> <code>' + escapeHtml(wells) + '</code></p>' : ''}`;
        command.append(detailBox);
      }
      const disclosures = document.createElement('div');
      disclosures.className = 'rs-step-disclosures';
      if (cmds.length) {
        const cmdDetails = document.createElement('details');
        cmdDetails.className = 'rs-step-cli rs-step-cmd';
        cmdDetails.dataset.rsCmdStep = current.index;
        const cmdCount = zh ? `${cmds.length} 条` : `${cmds.length} ${cmds.length === 1 ? 'cmd' : 'cmds'}`;
        const summary = document.createElement('summary');
        summary.innerHTML = `<span class="rs-step-disclosure-label">${escapeHtml(t.cmdHeading)}</span><span class="rs-cli-badge">${escapeHtml(cmdCount)}</span>`;
        const body = document.createElement('div');
        body.className = 'rs-cli-body';
        body.append(commandBox(cmds, t.cmdHeading, zh));
        cmdDetails.append(summary, body);
        cmdDetails.open = state.expandedCmdStep === current.index;
        cmdDetails.addEventListener('toggle', () => {
          if (state.playing && cmdDetails.open) stopPlayback();
          if (cmdDetails.isConnected) state.expandedCmdStep = cmdDetails.open ? current.index : null;
        });
        disclosures.append(cmdDetails);
      } else {
        const note = document.createElement('p');
        note.className = 'rs-call-context';
        note.textContent = zh ? '仅记录调度时刻，未保存调用原文。' : 'Only the scheduler time was recorded.';
        disclosures.append(note);
      }
      const receiptDetails = document.createElement('details');
      receiptDetails.className = 'rs-step-cli rs-step-receipt';
      receiptDetails.dataset.rsCliStep = current.index;
      receiptDetails.innerHTML = `
        <summary><span class="rs-step-disclosure-label">${escapeHtml(zh ? '公开回执' : 'Public receipt')}</span><span class="rs-cli-badge">JSON</span></summary>
        <div class="rs-cli-body">
          <pre class="rs-cli-pre"><code>${escapeHtml(raw)}</code></pre>
        </div>`;
      receiptDetails.open = state.expandedReceiptStep === current.index;
      receiptDetails.addEventListener('toggle', () => {
        if (state.playing && receiptDetails.open) stopPlayback();
        if (receiptDetails.isConnected) state.expandedReceiptStep = receiptDetails.open ? current.index : null;
      });
      disclosures.append(receiptDetails);
      command.append(disclosures);
    }
    const scrollKey = `${state.lang}:${run.id || 'hall:' + state.l5Variant}:${current.index}:${state.traceFilter}`;
    if (state.lastScrolledKey !== scrollKey) {
      state.lastScrolledKey = scrollKey;
      keepTraceInView(active || els.traceList.lastElementChild);
    }
  }

  function revealTracePanel(panel) {
    const box = els.traceScroll;
    if (!panel || !box || box.scrollHeight <= box.clientHeight) return;
    const a = panel.getBoundingClientRect();
    const b = box.getBoundingClientRect();
    if (a.bottom > b.bottom) {
      box.scrollTop += Math.min(a.bottom - b.bottom + 8, Math.max(0, a.top - b.top));
    }
  }

  function keepTraceInView(item) {
    const box = els.traceScroll;
    if (!item || box.scrollHeight <= box.clientHeight) return;
    const a = item.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (a.top < b.top || a.bottom > b.bottom) {
      box.scrollTop += a.top - b.top - Math.max(5, (b.height - a.height) / 2);
    }
  }

  function hallActor(data, s) {
    return s.actor === 'agent' ? (state.lang === 'zh' ? '策略判定' : 'Policy decision')
      : l5DeviceDisplayName(data, s.device, s.asset);
  }

  function l5DeviceDisplayName(recordedData, deviceId, assetId) {
    const dev = (recordedData?.layout?.devices || []).find((d) => d.device_id === deviceId);
    if (dev) {
      return state.lang === 'zh' ? dev.name_zh || dev.name_en || deviceId : dev.name_en || dev.name_zh || deviceId;
    }
    return deviceId || assetId || 'workcell';
  }

  function l5CarrierRouteColor(carrierId, quarantined) {
    if (quarantined) return '#d14343';
    if (carrierId?.includes('lnp') || carrierId?.includes('dls')) return '#d9822b';
    if (carrierId?.includes('cell') || carrierId?.includes('backup')) return '#2a9d8f';
    return '#426bc0';
  }

  function l5TimeLapseMeta(step) {
    if (!step || typeof step !== 'object') return null;
    if (step.time_lapse && typeof step.time_lapse === 'object') {
      const dur = Number(step.time_lapse.duration_s || 0);
      if (dur >= 3600) {
        return {
          duration_s: dur,
          temperature_c: Number(step.time_lapse.temperature_c ?? 37),
          co2_pct: Number(step.time_lapse.co2_pct ?? 5),
        };
      }
    }
    const dur = Math.max(0, Number(step.t_end_s || 0) - Number(step.t_start_s || 0));
    const act = String(step.action || '').toLowerCase();
    if (dur >= 3600 && (act.includes('incubat') || step.asset === 'plate_incubator')) {
      return { duration_s: Math.round(dur), temperature_c: 37, co2_pct: 5 };
    }
    return null;
  }

  function formatL5TimeLapseBadge(step, lang, { compact = false } = {}) {
    const meta = l5TimeLapseMeta(step);
    if (!meta) return '';
    const hours = Math.round((meta.duration_s / 3600) * 10) / 10;
    const temp = Math.round(meta.temperature_c * 10) / 10;
    const co2 = Math.round(meta.co2_pct * 10) / 10;
    if (compact) {
      return lang === 'zh' ? `${hours} h 孵育快进` : `${hours} h Time-Lapse`;
    }
    if (lang === 'zh') {
      return `${hours} 小时 ${temp} °C 恒温孵育快进`;
    }
    return `${hours} h · ${temp} °C · ${co2}% CO2 Time-Lapse`;
  }

  function l5CarrierTagVariant(carrierId, quarantined) {
    if (quarantined) return 'quarantined';
    if (carrierId?.includes('lnp') || carrierId?.includes('dls')) return 'amber';
    if (carrierId?.includes('cell') || carrierId?.includes('backup')) return 'teal';
    return 'p1';
  }

  function l5CarrierBarClass(carrierId, quarantined) {
    if (quarantined) return 'is-carrier-red';
    if (carrierId?.includes('lnp') || carrierId?.includes('dls')) return 'is-carrier-amber';
    if (carrierId?.includes('cell') || carrierId?.includes('backup')) return 'is-carrier-teal';
    return 'is-carrier-blue';
  }

  function renderL5FindingCard(recordedData, variant, step) {
    const t = ui();
    const nSteps = variant.steps.length;
    const isLast = state.stepIndex === nSteps - 1;
    const isHandoff = Boolean(step.maglev_handoff);
    const hasDecision = Boolean(step.decision);
    const isQ = step.scene?.carrier_status?.[step.carrier_id] === 'quarantined';

    if (els.sideStep) els.sideStep.textContent = t.stepOf(state.stepIndex + 1, nSteps);
    if (els.sideTime) els.sideTime.textContent = t.stepWindow(step.t_start_s, step.t_end_s);

    if (els.sideRole) {
      if (hasDecision || step.actor === 'agent') {
        els.sideRole.textContent = t.roleAgent;
        els.sideRole.dataset.role = 'agent';
      } else if (isHandoff || step.actor === 'transport') {
        els.sideRole.textContent = t.l5RoleTransport;
        els.sideRole.dataset.role = 'scheduler';
      } else {
        els.sideRole.textContent = t.roleInstrument;
        els.sideRole.dataset.role = 'instrument';
      }
    }

    if (els.sidePlate) {
      if (step.carrier_id) {
        els.sidePlate.textContent = step.carrier_id;
        els.sidePlate.dataset.plate = l5CarrierTagVariant(step.carrier_id, isQ);
        els.sidePlate.hidden = false;
      } else {
        els.sidePlate.hidden = true;
      }
    }

    if (els.sideDevice) {
      const name = hallActor(recordedData, step);
      const islTag = step.island && step.island !== 'spine' ? ` (${step.island})` : '';
      els.sideDevice.textContent = step.actor === 'agent' ? name : `${name}${islTag}`;
    }
    if (els.sideTimeLapse) {
      const tlText = formatL5TimeLapseBadge(step, state.lang);
      els.sideTimeLapse.textContent = tlText;
      els.sideTimeLapse.hidden = !tlText;
    }
    updateL5StageLocCapsule(step);
    if (els.sideTitle) els.sideTitle.textContent = localized(step.title, state.lang);
    // The frozen narration predates the public wording. A handoff alone
    // says nothing about quality clearance, especially in the blind run.
    if (els.sideSummary) els.sideSummary.textContent = localized(step.detail, state.lang)
      .replaceAll('放行批次', '当前批次').replaceAll('实测', '仿真测得')
      .replaceAll('真实 ', '仿真 ').replaceAll('Live ', 'Simulated ');

    if (els.sideCallout && els.sideCalloutLabel && els.sideCalloutText) {
      if (hasDecision) {
        const dp = step.decision;
        els.sideCallout.dataset.kind = 'decision';
        els.sideCalloutLabel.textContent =
          state.lang === 'zh' ? '公开 DLS 质控决策' : 'Public DLS QC Decision';
        els.sideCalloutText.textContent = state.lang === 'zh'
          ? `仿真读数 ${dp.observed_z_average_nm} nm，PDI ${dp.observed_pdi}。${dp.policy === 'adaptive' ? '反馈策略选择纠偏。' : '盲跑策略继续原计划。'}`
          : `Simulated reading of ${dp.observed_z_average_nm} nm, PDI ${dp.observed_pdi}. ${dp.policy === 'adaptive' ? 'The adaptive policy changes course.' : 'The blind policy keeps its original plan.'}`;
      } else if (isLast) {
        const m = variant.evaluation?.metrics || {};
        els.sideCallout.dataset.kind = variant.success ? 'pass' : 'fail';
        els.sideCalloutLabel.textContent = variant.success ? t.outcomePassLabel : t.outcomeFailLabel;
        els.sideCalloutText.textContent =
          state.lang === 'zh'
            ? `终检 DLS ${m.final_dls_z_average_nm} nm (PDI ${m.final_dls_pdi})，24 h 细胞活力 ${m.treated_viability_pct}%，RT-qPCR ΔCt +${m.delta_ct_vs_untreated}（估算敲低 ${m.estimated_knockdown_pct}%）。`
            : `Final DLS ${m.final_dls_z_average_nm} nm (PDI ${m.final_dls_pdi}), 24 h cell viability ${m.treated_viability_pct}%, RT-qPCR delta-Ct +${m.delta_ct_vs_untreated} (${m.estimated_knockdown_pct}% knockdown).`;
      } else {
        const failedRead = step.readings?.find((r) => r.modality === 'dls' && r.qc_pass === false);
        const dlsFail = failedRead?.measurements?.[0];
        if (dlsFail) {
          els.sideCallout.dataset.kind = 'fault';
          els.sideCalloutLabel.textContent =
            state.lang === 'zh' ? '公开 DLS 质控超标预警' : 'Public DLS QC Out-of-Spec Alert';
          els.sideCalloutText.textContent =
            state.lang === 'zh'
              ? `仿真读数为 ${dlsFail.z_average_nm} nm，PDI 为 ${dlsFail.pdi}。记录中的本次质控未通过。`
              : `Simulated reading of ${dlsFail.z_average_nm} nm, PDI ${dlsFail.pdi}. This check failed in the recording.`;
        } else {
          els.sideCallout.dataset.kind = 'goal';
          els.sideCalloutLabel.textContent = t.goalLabel;
          els.sideCalloutText.textContent =
            state.lang === 'zh'
              ? '观察规则策略如何响应首轮 DLS 异常读数、完成返工复测，并追踪后续细胞活力与 RT-qPCR 终检结果。'
              : 'Follow how the rule-based policy responds to an unexpected DLS reading, reworks the batch, and tracks final viability and RT-qPCR outcomes.';
        }
      }
    }
  }

  function renderL5DlsSvg(dlsReadings) {
    const W = Math.max(300, Math.min(680, els.panelReadings.clientWidth - 40));
    const H = 205;
    const padL = 52;
    const padR = 18;
    const padT = 22;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxD = 420;
    const xOf = (nm) => padL + (Math.max(0, Math.min(maxD, nm)) / maxD) * plotW;

    // Only peak positions and their intensity shares were recorded. A smoothed
    // density curve would imply unrecorded widths and intermediate samples.
    const peaks = (reading, color) => (reading?.measurements?.[0]?.peaks || [])
      .filter((peak) => Number.isFinite(peak.radius_nm) && Number.isFinite(peak.percent_intensity))
      .map((peak) => {
        const diameter = peak.radius_nm * 2;
        const x = xOf(diameter);
        const y = padT + plotH * (1 - peak.percent_intensity / 100);
        return `<g fill="${color}"><title>${diameter.toFixed(2)} nm · ${peak.percent_intensity}%</title>
          <line x1="${x}" y1="${padT + plotH}" x2="${x}" y2="${y}" stroke="${color}" stroke-width="3"/>
          <circle cx="${x}" cy="${y}" r="4"/>
          <text x="${x}" y="${y - 9}" text-anchor="middle" font-size="12">${diameter.toFixed(1)} nm</text></g>`;
      }).join('');

    const ticksX = (W < 420 ? [0, 200, 400] : [0, 100, 200, 300, 400])
      .map((nm) => {
        const x = xOf(nm);
        return `<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${padT + plotH}" stroke="#e2e8f0" stroke-dasharray="3 3"/>
          <text x="${x.toFixed(1)}" y="${H - padB + 16}" text-anchor="middle" fill="#475569" font-size="10.5">${nm} nm</text>`;
      })
      .join('');
    const ticksY = [0, 50, 100]
      .map((pct) => {
        const y = padT + plotH * (1 - pct / 100);
        return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#dce3ee" stroke-dasharray="${pct === 0 ? 'none' : '3 3'}"/>
          <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#5b667a" font-size="10.5">${pct}%</text>`;
      })
      .join('');

    const att1 = dlsReadings[0];
    const att2 = dlsReadings[1];
    const isZh = state.lang === 'zh';
    const att1Label = att1
      ? `${isZh ? '首轮制剂' : 'Attempt 1'}: ${att1.measurements[0].z_average_nm} nm (PDI ${att1.measurements[0].pdi})`
      : '';
    const att2Label = att2
      ? `${isZh ? '返工复测' : 'Attempt 2'}: ${att2.measurements[0].z_average_nm} nm (PDI ${att2.measurements[0].pdi})`
      : '';

    return `
      <div class="rs-chart-box">
        <svg viewBox="0 0 ${W} ${H}" class="rs-reads-svg rs-peak-svg" role="img" aria-label="${isZh ? '仿真记录中的 DLS 峰位和光强占比' : 'Recorded DLS peaks and intensity shares'}">
          ${ticksY}
          ${ticksX}
          <text x="14" y="${padT + plotH / 2}" text-anchor="middle" fill="#495468" font-size="10.5" font-weight="600" transform="rotate(-90 14 ${padT + plotH / 2})">${isZh ? '散射光强 %' : 'Intensity %'}</text>
          ${peaks(att1, '#d14343')}
          ${peaks(att2, '#1f7a68')}
        </svg>
        <p class="rs-chart-caption">${isZh ? '横轴为峰位直径，纵轴为各峰的光强占比。上方显示 Z 均粒径。' : 'Each point shows a peak diameter and its intensity share. The card above shows the Z-average.'}</p>
      </div>
      <div class="rs-l5-legend-row">
        ${att1Label ? `<span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#d14343"></i>${escapeHtml(att1Label)}</span>` : ''}
        ${att2Label ? `<span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#1f7a68"></i>${escapeHtml(att2Label)}</span>` : ''}
      </div>
    `;
  }

  function renderL5ViabilitySvg(cellReading) {
    const W = 680;
    const H = 205;
    const padL = 52;
    const padR = 82;
    const padT = 22;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const rows = (cellReading?.measurements || []).slice(0, 12);
    const n = Math.max(1, rows.length);
    const slotW = plotW / n;
    const barW = Math.min(34, Math.max(14, slotW * 0.56));

    const ticks = [0, 25, 50, 75, 100]
      .map((pct) => {
        const y = padT + plotH * (1 - pct / 100);
        return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#dce3ee" stroke-dasharray="${pct === 0 ? 'none' : '3 3'}"/>
          <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#5b667a" font-size="10.5">${pct}%</text>`;
      })
      .join('');
    const specY = padT + plotH * (1 - 90 / 100);
    const specLine = `<line x1="${padL}" y1="${specY.toFixed(1)}" x2="${W - padR}" y2="${specY.toFixed(1)}" stroke="#c94032" stroke-width="1.4" stroke-dasharray="5 3"/>
      <text x="${W - padR + 8}" y="${(specY + 3.5).toFixed(1)}" text-anchor="start" fill="#b43123" font-size="10.5" font-weight="600">QC &gt;= 90%</text>`;

    const isZh = state.lang === 'zh';
    const bars = rows
      .map((m, idx) => {
        const val = Number(m.viability_pct || 0);
        const conf = Number(m.confluence_pct || 0);
        const x = padL + idx * slotW + (slotW - barW) / 2;
        const bh = Math.max(2, (val / 100) * plotH);
        const y = padT + plotH - bh;
        const isTreated = m.group === 'lnp_treated';
        const fill = isTreated ? (val >= 90 ? '#3d5fa3' : '#d14343') : '#1f7a68';
        const groupLabel = isTreated
          ? (isZh ? 'LNP 给药组' : 'LNP-Treated')
          : (isZh ? '未处理对照' : 'Untreated Control');
        const tip = isZh
          ? `${m.well}（${groupLabel}）：细胞活力 ${val.toFixed(2)}%，汇合度 ${conf.toFixed(1)}%`
          : `${m.well} (${groupLabel}): cell viability ${val.toFixed(2)}%, confluence ${conf.toFixed(1)}%`;
        return `
          <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}" opacity="0.92">
            <title>${escapeHtml(tip)}</title>
          </rect>
          <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" text-anchor="middle" fill="#1b2434" font-size="9.5" font-weight="600">${val.toFixed(1)}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${H - padB + 16}" text-anchor="middle" fill="#3a4558" font-size="10.5" font-weight="600">${escapeHtml(m.well)}</text>
        `;
      })
      .join('');

    return `
      <div class="rs-chart-box">
        <svg viewBox="0 0 ${W} ${H}" class="rs-reads-svg" role="img" aria-label="24 h cell viability per well">
          ${ticks}
          <text x="14" y="${padT + plotH / 2}" text-anchor="middle" fill="#495468" font-size="10.5" font-weight="600" transform="rotate(-90 14 ${padT + plotH / 2})">${isZh ? '活力 %' : 'Viability %'}</text>
          ${specLine}
          ${bars}
        </svg>
      </div>
      <div class="rs-l5-legend-row">
        <span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#3d5fa3"></i>${isZh ? 'LNP 给药组' : 'LNP-Treated'} (${Number(cellReading?.mean_treated_viability_pct || 0).toFixed(2)}%)</span>
        <span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#1f7a68"></i>${isZh ? '未处理对照' : 'Untreated Control'} (${Number(cellReading?.mean_untreated_viability_pct || 0).toFixed(2)}%)</span>
      </div>
    `;
  }

  function renderL5QpcrSvg(qpcrReading) {
    const W = 680;
    const H = 205;
    const padL = 52;
    const padR = 18;
    const padT = 22;
    const padB = 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const curves = qpcrReading?.measurements || [];
    const maxRfu = Math.max(2.0, ...curves.flatMap((c) => c.corrected_rfu || [0]));
    const maxCycle = Math.max(40, ...curves.map((c) => (c.corrected_rfu?.length || 1) - 1));
    const xOf = (cy) => padL + (cy / maxCycle) * plotW;
    const yOf = (rfu) => padT + plotH * (1 - Math.max(0, Math.min(maxRfu, rfu)) / maxRfu);

    const ticksX = [0, 10, 20, 30, 40]
      .map((cy) => {
        const x = xOf(cy);
        return `<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${padT + plotH}" stroke="#e2e8f0" stroke-dasharray="3 3"/>
          <text x="${x.toFixed(1)}" y="${H - padB + 16}" text-anchor="middle" fill="#475569" font-size="10.5">C${cy}</text>`;
      })
      .join('');
    const ticksY = [0, 0.5, 1.0, 1.5, 2.0]
      .map((v) => {
        const y = yOf(v);
        return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="#dce3ee" stroke-dasharray="${v === 0 ? 'none' : '3 3'}"/>
          <text x="${padL - 8}" y="${(y + 4).toFixed(1)}" text-anchor="end" fill="#5b667a" font-size="10.5">${v.toFixed(1)}</text>`;
      })
      .join('');

    const isZh = state.lang === 'zh';
    const threshY = yOf(0.1);
    const threshLabel = isZh ? 'Ct 阈值' : 'Ct threshold';
    const threshLine = `<line x1="${padL}" y1="${threshY.toFixed(1)}" x2="${W - padR}" y2="${threshY.toFixed(1)}" stroke="#d97706" stroke-width="1.3" stroke-dasharray="4 3"/>
      <text x="${W - padR}" y="${(threshY - 4).toFixed(1)}" text-anchor="end" fill="#b45309" font-size="10" font-weight="600">${escapeHtml(threshLabel)}</text>`;

    const paths = curves
      .map((c) => {
        const arr = c.corrected_rfu || [];
        if (!arr.length) return '';
        const d = arr
          .map((v, cy) => `${cy === 0 ? 'M' : 'L'}${xOf(cy).toFixed(1)},${yOf(v).toFixed(1)}`)
          .join(' ');
        const isNtc = c.group === 'ntc' || c.well === 'H1' || c.status === 'undetermined';
        const isUntreated = c.group === 'untreated_control' || c.well?.startsWith('B');
        const groupLabel = isNtc
          ? (isZh ? 'NTC 空白' : 'NTC Blank')
          : isUntreated
            ? (isZh ? '未处理对照' : 'Untreated Control')
            : (isZh ? 'LNP 给药组' : 'LNP-Treated');
        const stroke = isNtc ? '#94a3b8' : isUntreated ? '#1f7a68' : '#3d5fa3';
        const width = isNtc ? 1.5 : 2.1;
        return `<path d="${d}" fill="none" stroke="${stroke}" stroke-width="${width}" opacity="0.88"><title>${escapeHtml(c.well)} (${escapeHtml(groupLabel)}): Ct ${c.ct ?? 'ND'}</title></path>`;
      })
      .join('');

    return `
      <div class="rs-chart-box">
        <svg viewBox="0 0 ${W} ${H}" class="rs-reads-svg" role="img" aria-label="RT-qPCR amplification curves">
          ${ticksY}
          ${ticksX}
          <text x="14" y="${padT + plotH / 2}" text-anchor="middle" fill="#495468" font-size="10.5" font-weight="600" transform="rotate(-90 14 ${padT + plotH / 2})">RFU</text>
          ${threshLine}
          ${paths}
        </svg>
      </div>
      <div class="rs-l5-legend-row">
        <span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#3d5fa3"></i>${isZh ? 'LNP 给药组' : 'LNP-Treated'} (Ct ${Number(qpcrReading?.mean_treated_ct || 0).toFixed(2)})</span>
        <span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#1f7a68"></i>${isZh ? '未处理对照' : 'Untreated Control'} (Ct ${Number(qpcrReading?.mean_untreated_ct || 0).toFixed(2)})</span>
        <span class="rs-l5-legend-item"><i class="rs-l5-legend-swatch" style="background:#94a3b8"></i>${isZh ? 'NTC 空白' : 'NTC Blank'} (${qpcrReading?.ntc_ct ?? 'ND'})</span>
      </div>
    `;
  }

  function renderL5ReadingsView(recordedData, variant, step) {
    const container = els.panelReadings;
    if (!container || !variant || !step) return;
    const t = ui();
    // A decision can share its timestamp with a preceding read. Use both
    // the producing step and its completion time to keep scrubbing causal.
    const readings = variant.steps.slice(0, state.stepIndex + 1)
      .flatMap((s) => s.readings || [])
      .filter((reading) => reading.t_end_s <= step.t_end_s);
    const dlsReadings = readings.filter((r) => r.modality === 'dls' || r.asset === 'wyatt_dynapro_pr3');
    const cellReading = readings.find((r) => r.modality === 'cell_imaging' || r.asset === 'cell_imager');
    const qpcrReading = readings.find(
      (r) => r.modality === 'rt_qpcr' || r.modality === 'qpcr' || r.asset === 'qpcr_cycler',
    );
    const isZh = state.lang === 'zh';
    const finalIndex = variant.steps.length - 1;
    const atEnd = state.stepIndex === finalIndex;
    const next = variant.steps.findIndex((s, i) => i > state.stepIndex && s.readings?.length);
    const lastDls = dlsReadings.at(-1);
    const size = lastDls?.measurements?.[0];
    const latest = qpcrReading ? 'qpcr' : cellReading ? 'viability' : size ? 'dls' : null;
    const assay = state.l5SelectedAssay === 'auto' ? latest : state.l5SelectedAssay;
    const scope = atEnd
      ? (isZh ? '终局仿真读数汇总' : 'Final simulation readings summary')
      : (isZh ? `截至第 ${step.step} 步的仿真读数` : `Simulation readings through step ${step.step}`);
    const jump = (index, label) =>
      `<button type="button" class="rs-chip-btn" data-l5-jump="${index}">${escapeHtml(label)}</button>`;
    const actions = [
      next >= 0 && next < finalIndex ? jump(next, t.l5NextRead(next + 1)) : '',
      atEnd ? '' : jump(finalIndex, t.l5ShowFinal),
    ].join('');
    const card = (key, label, value, detail, passed) => {
      const status = passed == null ? '' : passed ? 'is-pass' : 'is-fail';
      const pending = isZh ? '尚无读数' : 'No reading yet';
      return `<button type="button" class="rs-l5-kpi ${status}" data-l5-assay="${key}"
          aria-pressed="${String(assay === key)}" ${value == null ? 'disabled' : ''}>
          <span class="rs-l5-kpi-lbl">${escapeHtml(label)}</span>
          <span class="rs-l5-kpi-val">${escapeHtml(value ?? pending)}</span>
          ${detail ? `<span class="rs-l5-kpi-sub">${escapeHtml(detail)}</span>` : ''}
        </button>`;
    };
    const dlsLabel = isZh ? 'DLS Z 均粒径 / PDI' : 'DLS Z-Avg / PDI';
    const dlsDetail = size && (dlsReadings.length > 1
      ? (isZh ? '复测' : 'Retest') : (isZh ? '首轮' : 'First reading'));
    const control = isZh ? '对照组' : 'Control';
    const cards = [
      card('dls', dlsLabel, size && `${size.z_average_nm} nm · ${size.pdi}`,
        dlsDetail, lastDls?.qc_pass),
      card('viability', t.l5AssayViability, cellReading && `${cellReading.mean_treated_viability_pct}%`,
        cellReading && `${control} ${cellReading.mean_untreated_viability_pct}%`),
      card('qpcr', 'RT-qPCR ΔCt', qpcrReading && String(qpcrReading.delta_ct_vs_untreated),
        qpcrReading && `${isZh ? '估算敲低' : 'Estimated knockdown'} ${qpcrReading.estimated_knockdown_pct}%`),
    ].join('');
    let chart = '';
    if (assay === 'viability' && cellReading) chart = renderL5ViabilitySvg(cellReading);
    else if (assay === 'qpcr' && qpcrReading) chart = renderL5QpcrSvg(qpcrReading);
    else if (assay === 'dls' && size) chart = renderL5DlsSvg(dlsReadings);
    container.innerHTML = `
      <div class="rs-l5-scope"><p>${escapeHtml(scope)}</p>${actions}</div>
      <div class="rs-l5-kpi-grid" role="group" aria-label="${escapeHtml(scope)}">${cards}</div>
      ${chart}`;
    container.querySelectorAll('[data-l5-assay]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.l5SelectedAssay = btn.dataset.l5Assay;
        renderL5ReadingsView(recordedData, variant, step);
        container.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
      });
    });
    container.querySelectorAll('[data-l5-jump]').forEach((btn) => {
      btn.addEventListener('click', () => {
        stopPlayback();
        clearStepSelection();
        state.stepIndex = Number(btn.dataset.l5Jump);
        renderActiveRun();
        syncUrlState();
        container.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
      });
    });
  }

  function renderL5PlateView(recordedData, variant, step) {
    const container = els.panelPlate;
    if (!container || !variant || !step) return;
    const t = ui();
    const plateMap = step.plate_wells || {};
    const locs = step.scene?.carrier_locations || {};
    const statuses = step.scene?.carrier_status || {};
    const seals = step.scene?.carrier_seals || {};
    const carriers = plateKeyOrder(plateMap, step.carrier_id);
    if (!carriers.length) {
      container.textContent = '';
      return;
    }
    if (!state.selectedPlateId || !carriers.includes(state.selectedPlateId)) {
      state.selectedPlateId = carriers[0];
    }
    const cid = state.selectedPlateId;
    const pData = plateMap[cid] || { wells: {}, sealed: false, status: 'active' };
    const wells = pData.wells || {};
    const isQ = (pData.status || statuses[cid]) === 'quarantined';
    const isSealed = Boolean(pData.sealed || seals[cid] === 'sealed');

    let maxVol = 100;
    for (const info of Object.values(wells)) {
      if (Number(info?.nominal_ul || 0) > maxVol) maxVol = Number(info.nominal_ul);
    }

    const plateSwitchHtml =
      carriers.length > 1
        ? `<div class="rs-plate-switch" role="group" aria-label="${escapeHtml(t.plateSelect)}">
            ${carriers
              .map(
                (id) =>
                  `<button type="button" class="rs-chip-btn${id === cid ? ' is-active' : ''}" data-rs-plate="${escapeHtml(id)}" aria-pressed="${String(id === cid)}">${escapeHtml(id)}</button>`,
              )
              .join('')}
           </div>`
        : `<span class="rs-plate-id-pill">${escapeHtml(cid)}</span>`;

    const sealBadge = isQ
      ? `<span class="rs-seal-badge is-quarantined">${escapeHtml(t.l5PlateQuarantined)}</span>`
      : isSealed
        ? `<span class="rs-seal-badge is-sealed">${escapeHtml(t.plateSealed)}</span>`
        : `<span class="rs-seal-badge">${escapeHtml(t.plateOpen)}</span>`;

    let gridHtml = '<div class="rs-well-grid" role="grid" aria-label="96-well plate">';
    gridHtml += '<span class="rs-well-corner" aria-hidden="true"></span>';
    for (const c of COLS) {
      gridHtml += `<span class="rs-well-col-hdr" aria-hidden="true">${c}</span>`;
    }
    for (const r of ROWS) {
      gridHtml += `<span class="rs-well-row-hdr" aria-hidden="true">${r}</span>`;
      for (const c of COLS) {
        const wid = `${r}${c}`;
        const wInfo = wells[wid];
        const nom = Number(wInfo?.nominal_ul || 0);
        const fillPct = nom > 0 ? Math.max(20, Math.min(100, Math.round((nom / maxVol) * 100))) : 0;
        const cls = ['rs-well-cell'];
        if (nom > 0) cls.push('has-liquid');
        if (isQ && nom > 0) cls.push('is-quarantined');
        if (state.selectedWellId === wid) cls.push('is-selected');
        const role = wInfo?.role ? ` · ${wInfo.role}` : '';
        const label = `${wid}: ${nom > 0 ? `${nom} uL${role}` : 'empty'}`;
        gridHtml += `<button type="button" class="${cls.join(' ')}" data-rs-well="${wid}" title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}" style="--fill:${fillPct}%"><span class="rs-well-fill" aria-hidden="true"></span><span class="rs-well-dot" aria-hidden="true"></span></button>`;
      }
    }
    gridHtml += '</div>';

    let readoutHtml = `<p class="rs-well-inspector-empty">${escapeHtml(t.wellEmpty)}</p>`;
    if (state.selectedWellId) {
      const wid = state.selectedWellId;
      const wInfo = wells[wid] || {};
      const nomStr = wInfo.nominal_ul ? `${wInfo.nominal_ul} uL` : '0 uL';
      const roleStr = wInfo.role || wInfo.state || t.wellNone;
      readoutHtml = `
        <div class="rs-well-inspector-data">
          <strong>${escapeHtml(cid)} · ${escapeHtml(wid)}</strong>
          <span>${escapeHtml(t.wellNominal)}: <code>${escapeHtml(nomStr)}</code></span>
          <span>Role/State: <code>${escapeHtml(roleStr)}</code></span>
        </div>
      `;
    }

    container.innerHTML = `
      <div class="rs-plate-head">
        <div class="rs-plate-head-left">
          ${plateSwitchHtml}
          <span class="rs-plate-loc">${escapeHtml(pData.location || locs[cid] || '')}</span>
          ${sealBadge}
        </div>
      </div>
      ${gridHtml}
      <div class="rs-well-inspector" aria-live="polite">${readoutHtml}</div>
    `;

    container.querySelectorAll('[data-rs-plate]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedPlateId = btn.getAttribute('data-rs-plate');
        state.selectedWellId = null;
        renderL5PlateView(recordedData, variant, step);
      });
    });
    container.querySelectorAll('[data-rs-well]').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedWellId = btn.getAttribute('data-rs-well');
        renderL5PlateView(recordedData, variant, step);
      });
    });
  }

  function renderL5OccupancyView(recordedData, variant, step) {
    const container = els.panelOccupancy;
    if (!container || !variant) return;
    const t = ui();
    const occ = variant.occupancy || [];
    if (!occ.length) {
      container.innerHTML = `<div class="rs-empty-panel"><p>${escapeHtml(t.occEmpty)}</p></div>`;
      return;
    }

    const nSteps = Math.max(1, variant.steps.length);
    const isZh = state.lang === 'zh';
    const rowMap = new Map();
    for (const item of occ) {
      const devLabel = l5DeviceDisplayName(recordedData, item.device, item.asset);
      const islTag = item.island && item.island !== 'spine' ? `[${item.island}] ` : isZh ? '[主干] ' : '[Spine] ';
      const key = `${islTag}${devLabel}`;
      if (!rowMap.has(key)) rowMap.set(key, []);
      rowMap.get(key).push(item);
    }

    const playheadPct = ((state.stepIndex + 0.5) / nSteps) * 100;
    const rowsHtml = Array.from(rowMap.entries())
      .map(([rowName, items]) => {
        const bars = items
          .map((item) => {
            const idx = item.step - 1;
            const isCurrent = idx === state.stepIndex;
            const isQ = variant.steps[idx]?.scene?.carrier_status?.[item.carrier_id] === 'quarantined';
            const cls = [
              'rs-gantt-bar',
              idx > state.stepIndex ? 'is-future' : l5CarrierBarClass(item.carrier_id, isQ),
              isCurrent ? 'is-current' : '',
            ]
              .filter(Boolean)
              .join(' ');
            const tip = `#${item.step} ${rowName} (${item.carrier_id}): ${formatSeconds(item.t_start_s)} -> ${formatSeconds(item.t_end_s)}`;
            return `<button type="button" class="${cls}" data-from="${idx / nSteps}" data-until="${(idx + 1) / nSteps}"
              data-rs-step="${idx}" aria-current="${isCurrent ? 'step' : 'false'}" title="${escapeHtml(tip)}"
              aria-label="${escapeHtml(tip)}"><span></span></button>`;
          })
          .join('');
        return `
          <div class="rs-gantt-row">
            <span class="rs-gantt-label">${escapeHtml(rowName)}</span>
            <div class="rs-gantt-track rs-event-track">
              ${bars}
              <span class="rs-gantt-playhead" style="left:${playheadPct.toFixed(2)}%" aria-hidden="true"></span>
            </div>
          </div>
        `;
      })
      .join('');

    const handoffs = variant.handoffs || [];
    const stepByHandoff = new Map();
    variant.steps.forEach((s, i) => {
      if (s.maglev_handoff?.handoff_id) stepByHandoff.set(s.maglev_handoff.handoff_id, i);
    });
    const curHid = step?.maglev_handoff?.handoff_id || null;
    const hoRows = handoffs
      .map((ho) => {
        const idx = stepByHandoff.get(ho.handoff_id);
        if (idx === undefined) return '';
        const rowCls = ho.handoff_id === curHid ? 'is-current-row' : idx > state.stepIndex ? 'is-future' : '';
        return `
          <tr class="${rowCls}">
            <td><button type="button" class="rs-chip-btn" data-rs-step="${idx}">${escapeHtml(ho.handoff_id)}</button></td>
            <td><code>${escapeHtml(ho.carrier_id)}</code></td>
            <td>${escapeHtml(ho.src_island)} -> ${escapeHtml(ho.dst_island)}</td>
            <td>${Number(ho.path_m).toFixed(2)} m · ${Number(ho.transit_s).toFixed(1)} s</td>
          </tr>
        `;
      })
      .join('');

    const fmtStepTick = (n) => (isZh ? `第 ${n} 步` : `Step ${n}`);
    container.innerHTML = `
      <p class="rs-occ-hint">${isZh ? '按步骤等宽排列。点击色条查看记录时间。' : 'Each column is one step. Select a bar for recorded times.'}</p>
      <div class="rs-gantt">
        ${rowsHtml}
        <div class="rs-gantt-axis">
          <span class="rs-gantt-label" aria-hidden="true"></span>
          <div class="rs-gantt-ticks">
            <span>${fmtStepTick(1)}</span>
            <span>${fmtStepTick(Math.round(nSteps * 0.25))}</span>
            <span>${fmtStepTick(Math.round(nSteps * 0.5))}</span>
            <span>${fmtStepTick(Math.round(nSteps * 0.75))}</span>
            <span>${fmtStepTick(nSteps)}</span>
          </div>
        </div>
      </div>
      ${
        handoffs.length
          ? `<div class="rs-l5-handoff-wrap">
              <table class="rs-l5-table">
                <thead>
                  <tr><th>${escapeHtml(t.l5HandoffsTitle)}</th><th>${isZh ? '载具' : 'Carrier'}</th><th>${isZh ? '跨岛路径' : 'Route'}</th><th>${isZh ? '磁浮行程' : 'Maglev Leg'}</th></tr>
                </thead>
                <tbody>${hoRows}</tbody>
              </table>
            </div>`
          : ''
      }
    `;

    packOccupancyTargets(container);
    container.querySelectorAll('[data-rs-step]').forEach((el) => {
      el.addEventListener('click', () => {
        stopPlayback();
        state.stepIndex = Number(el.getAttribute('data-rs-step'));
        const selector = el.matches('.rs-gantt-bar') ? '.rs-gantt-bar' : '.rs-chip-btn';
        clearStepSelection();
        renderActiveRun();
        syncUrlState();
        container.querySelector(`${selector}[data-rs-step="${state.stepIndex}"]`)?.focus({ preventScroll: true });
      });
    });
  }

  function updateVisibilityChrome() {
    state.stationPoint = null;
    els.pin.hidden = true;
    const hall = isRecordedHall();
    const l53d = isL53DActive();
    const compact = hall ? !l53d : state.sceneUnavailable || !supportsWebGL2();
    els.panel3d.classList.toggle('is-compact', compact);
    els.fallback3d.hidden = !compact;
    const failed = hall ? state.l5Unavailable : state.sceneUnavailable;
    const canRetry = failed && supportsWebGL2() && (!hall || window.innerWidth >= 320) &&
      (hall || !state.sceneLost);
    const interrupted = hall ? !!state.l5LostCanvas : state.sceneLost;
    els.fallback3d.textContent = !compact ? '' : interrupted ? ui().gpuLost
      : canRetry ? ui().error3d : hall ? ui().compactReplay : ui().fallback3d;
    els.retry3d.hidden = !canRetry;
    els.retry3d.textContent = ui().retry3d;
    if (compact) els.reset3d.disabled = true;
    const hasMap = hasStationMap();
    const canSwitch = hasMap && allowsOriginalLayout();
    els.picker.hidden = compact || !hasMap;
    els.picker.classList.toggle('is-note-only', hasMap && !canSwitch);
    els.maglev.hidden = !canSwitch;
    els.original.hidden = !canSwitch;
    if (hasMap) {
      const screening = stationMaps[state.activeTabId] === 'screening_cell';
      if (canSwitch) {
        for (const key of ['maglev', 'original']) {
          const selected = (key === 'original') === state.preferOriginal;
          els[key].classList.toggle('is-active', selected);
          els[key].setAttribute('aria-pressed', String(selected));
          els[key].textContent = ui()[key === 'maglev' && screening ? 'screening' : key];
        }
      }
      els.mapNote.textContent = canSwitch && state.preferOriginal ? '' : screening ? ui().screeningNote : ui().mapNote;
    }
    els.pauseArrival.parentElement.hidden = !isTimed() || (isOptics() && state.activeDataView !== 'readings');
    els.pauseArrival.nextElementSibling.textContent =
      state.lang === 'zh' ? '每次决策后暂停' : 'Pause after each decision';
    els.dispatchPanel.hidden = !isTimed() || (isOptics() && state.activeDataView !== 'readings');
    els.viewBar.hidden = isTimed() && !isOptics();
    els.traceFilter.hidden = isTimed() && !isOptics();
    els.opticsFilters.hidden = true;
    if (els.opticsJumps) els.opticsJumps.hidden = !isOptics();
    root.classList.toggle('is-optics', isOptics());
    const isScaleTab = state.activeTabId === 'scale_pool';
    const isFallback2d = isScaleTab && !hall;
    root.classList.toggle('is-scale-mode', isFallback2d);
    root.classList.toggle('is-l5-3d-mode', l53d);
    if (els.layoutA) els.layoutA.hidden = isFallback2d;
    if (els.panelScale) els.panelScale.hidden = !isFallback2d;
    if (els.variantBar) els.variantBar.hidden = !isTimed();
    if (els.verdictPill) els.verdictPill.hidden = isFallback2d;

    if (hall || compact) els.canvas3d.hidden = true;
    if (!l53d) state.l5Stage?.setPlaying(false, state.speed);
    if (state.l5Canvas) state.l5Canvas.hidden = !l53d;
    if (state.l5Stage?.overlayWrap) state.l5Stage.overlayWrap.hidden = !l53d;
    const noteBar = ensureL5NoteBar();
    if (noteBar) {
      noteBar.hidden = !hall;
      if (hall) {
        const optics = isOptics() && activeL5Variant();
        if (optics) {
          const commands = optics.steps.reduce((n, step) => n + step.cli_commands.length, 0);
          noteBar.textContent = state.lang === 'zh'
            ? `质检策略根据公开读数逐板决策。机械臂和磁悬浮转运按记录的轨迹回放。本次录制使用 Workcell 和 IntegratedClock，全部 ${commands} 条 labdojo CLI 命令均通过严格回放校验。`
            : `The QC policy used public readings to decide what to do with each plate. Arms and maglev shuttles follow recorded paths. This run used Workcell and IntegratedClock. All ${commands} commands ran through the official labdojo CLI and passed strict replay.`;
        } else {
          noteBar.textContent = isOptics() ? '' : ui().l5EngNote;
        }
      }
    }

    const lineageAllowed = isLineageTabSupported() && !isFallback2d;
    if (els.viewLineageBtn) {
      els.viewLineageBtn.hidden = !lineageAllowed;
    }
    if (!lineageAllowed && state.activeDataView === 'lineage') {
      state.activeDataView = DEFAULT_DATA_VIEW[state.activeTabId] || 'readings';
    }

    if (els.panelReadings) els.panelReadings.hidden = isTimed() || isFallback2d || state.activeDataView !== 'readings';
    if (els.panelPlate) els.panelPlate.hidden = (isTimed() && !isOptics()) || isFallback2d || state.activeDataView !== 'plate';
    if (els.panelOccupancy) els.panelOccupancy.hidden = (isTimed() && !isOptics()) || isFallback2d || state.activeDataView !== 'occupancy';
    if (els.panelLineage) els.panelLineage.hidden = !lineageAllowed || state.activeDataView !== 'lineage';

    els.viewBtns.forEach((btn) => {
      const v = btn.getAttribute('data-rs-view');
      const active = !btn.hidden && v === state.activeDataView;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', String(active));
      btn.tabIndex = active ? 0 : -1;
    });
  }

  function showSelectedTab() {
    const selected = els.tabs.querySelector('[aria-selected="true"]');
    if (selected && els.tabs.scrollWidth > els.tabs.clientWidth) {
      const box = selected.getBoundingClientRect();
      const track = els.tabs.getBoundingClientRect();
      if (box.left < track.left || box.right > track.right) {
        els.tabs.scrollLeft += box.left - track.left - (track.width - box.width) / 2;
      }
    }
  }

  function ensureOpticsJumps() {
    if (els.opticsJumps || !els.variantBar || !els.colourCards) return els.opticsJumps;
    const node = document.createElement('div');
    node.className = 'rs-optics-jumps';
    node.id = 'rs-optics-jumps';
    node.setAttribute('role', 'group');
    node.hidden = true;
    els.colourCards.insertAdjacentElement('afterend', node);
    els.opticsJumps = node;
    return node;
  }

  function renderTabsTextAndSelection() {
    if (!els.tabs || !state.manifest?.tabs) return;
    els.colourCards.hidden = !isOptics();
    if (els.opticsJumps) els.opticsJumps.hidden = !isOptics();
    const btns = Array.from(els.tabs.querySelectorAll('[role="tab"]'));
    btns.forEach((btn) => {
      const tid = btn.getAttribute('data-rs-tab');
      const tab = state.manifest.tabs.find((item) => item.id === tid);
      const active = tid === state.activeTabId;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', String(active));
      btn.tabIndex = active ? 0 : -1;
      if (tab) {
        const titleEl = btn.querySelector('.rs-tab-title');
        if (titleEl) {
          titleEl.textContent = tab.kind === 'recorded_hall'
            ? (state.lang === 'zh' ? '四工区闭环回放' : 'Four-zone closed-loop replay')
            : localized(tab.title, state.lang);
        }
      }
    });
  }

  function renderStaticLabels() {
    const t = ui();
    if (els.btnStart) els.btnStart.setAttribute('aria-label', t.start);
    if (els.btnPrev) els.btnPrev.setAttribute('aria-label', t.prev);
    if (els.btnNext) els.btnNext.setAttribute('aria-label', t.next);
    if (els.dataHeading) els.dataHeading.textContent = t.dataHeading;
    if (els.reset3d) els.reset3d.textContent = t.reset3d;
    els.scrubberLabel.textContent = isTimed()
      ? (state.lang === 'zh' ? '仿真时间（秒）' : 'Simulation time in seconds') : t.scrubberLabel;
    if (!isTimed()) {
      els.scrubber.step = '1';
      els.scrubber.removeAttribute('aria-valuetext');
    }
    if (els.speedBtn) {
      els.speedBtn.title = isTimed()
        ? t.speedTitle.replace('1x / 2x', `${DISPATCH_RATE}x / ${2 * DISPATCH_RATE}x`)
        : t.speedTitle;
      els.speedBtn.textContent = `${state.speed * (isTimed() ? DISPATCH_RATE : 1)}x`;
    }
    const viewLabels = {
      plate: isOptics() ? (state.lang === 'zh' ? '色板轨迹' : 'Plate route') : t.viewPlate,
      readings: isOptics() ? (state.lang === 'zh' ? '仪器读数' : 'Readings') : t.viewReadings,
      occupancy: t.viewOccupancy,
      lineage: t.viewLineage,
    };
    els.viewBtns.forEach((btn) => {
      const v = btn.getAttribute('data-rs-view');
      if (v && viewLabels[v]) btn.textContent = viewLabels[v];
    });
    updatePlayButton();
  }

  function seekDispatch(index, phase = 1) {
    stopPlayback();
    state.stepIndex = index;
    clearStepSelection();
    state.dispatchPhase = phase;
    renderActiveRun();
    syncUrlState();
  }

  function renderDispatchStep(variant, step) {
    const zh = state.lang === 'zh';
    ensureOpticsJumps();
    if (els.opticsJumps) els.opticsJumps.hidden = !isOptics();
    const update = renderOptics(els, variant, step, zh, seekDispatch, {
      activeDataView: state.activeDataView,
      packOccupancyTargets,
      traceFilter: state.traceFilter,
    });
    const call = preview ? preview.timedEvidence(els, variant, step, zh)
      : mountTimedCommand(els, variant, step, zh);
    const scrollKey = `${state.lang}:${variant.id || OPTICS_ID}:${step.index}:${state.traceFilter}`;
    state.dispatchReadout = phase => {
      update(phase);
      call(phase);
      if (state.lastScrolledKey !== scrollKey) {
        state.lastScrolledKey = scrollKey;
        keepTraceInView(els.traceList.querySelector('.rs-trace-item.is-active') || els.traceList.lastElementChild);
      }
    };
    updateL5StageLocCapsule(step);
    drawDispatchPhase();
  }

  function renderActiveRun({ skip3dSync = false } = {}) {
    renderTabsTextAndSelection();
    renderStaticLabels();
    if (state.loadStatus !== 'ready') {
      showLoadStatus(state.loadStatus);
      return;
    }
    updateVisibilityChrome();

    const tab = currentTab();
    if (!tab) return;
    if (tab.id === 'scale_pool' || isTimed()) {
      if (!isRecordedHall()) {
        renderScalePoolView(tab);
        return;
      }
      const recordedData = state.l5RecordedData;
      const variant = activeL5Variant();
      if (!recordedData || !variant?.steps?.length) return;
      state.stepIndex = Math.max(0, Math.min(variant.steps.length - 1, state.stepIndex));
      const step = variant.steps[state.stepIndex];
      const t = ui();
      if (els.clock) els.clock.textContent = t.simClock(step.t_end_s);
      if (els.stepCounter) els.stepCounter.textContent = t.stepOf(state.stepIndex + 1, variant.steps.length);
      if (!isTimed()) {
        els.sourceBadge.textContent = isL53DActive() ? `${t.recordedPolicy} · ${t.motionNote}` : t.recordedPolicy;
        if (els.budgetSummary) els.budgetSummary.textContent = '';
        const atEnd = state.stepIndex === variant.steps.length - 1;
        els.verdictPill.hidden = !atEnd;
        els.verdictPill.textContent = atEnd ? (variant.success ? t.verdictPass(variant.score) : t.verdictFail(variant.score)) : '';
        if (atEnd) els.verdictPill.dataset.verdict = variant.success ? 'pass' : 'fail';
        else delete els.verdictPill.dataset.verdict;
      }
      if (els.scrubber) {
        els.scrubber.max = String(isTimed() ? variant.duration_s : Math.max(0, variant.steps.length - 1));
        els.scrubber.step = isTimed() ? 'any' : '1';
        if (!isTimed()) els.scrubber.value = String(state.stepIndex);
        els.scrubber.disabled = variant.steps.length <= 1;
      }
      if (els.btnStart) els.btnStart.disabled = state.stepIndex === 0;
      if (els.btnPrev) els.btnPrev.disabled = state.stepIndex === 0;
      if (els.btnNext) els.btnNext.disabled = state.stepIndex >= variant.steps.length - 1;
      if (els.btnPlay) els.btnPlay.disabled = false;

      if (isTimed()) {
        renderDispatchStep(variant, step);
      } else {
        renderL5FindingCard(recordedData, variant, step);
        renderTraceList(variant, step, recordedData);
      }
      if (els.status3d && state.l5Stage?.ready) els.status3d.textContent = t.l5Ready;
      if (!skip3dSync && isL53DActive()) syncL5Hall3D(recordedData, variant, step);
      if (isTimed()) return;
      if (state.activeDataView === 'plate') {
        renderL5PlateView(recordedData, variant, step);
      } else if (state.activeDataView === 'readings') {
        renderL5ReadingsView(recordedData, variant, step);
      } else if (state.activeDataView === 'occupancy') {
        renderL5OccupancyView(recordedData, variant, step);
      }
      return;
    }

    const run = activeRun();
    if (!run || !run.steps?.length) return;
    state.stepIndex = Math.max(0, Math.min(run.steps.length - 1, state.stepIndex));
    const step = run.steps[state.stepIndex];
    const t = ui();

    if (els.clock) els.clock.textContent = t.simClock(step.t_end);
    if (els.stepCounter) els.stepCounter.textContent = t.stepOf(state.stepIndex + 1, run.steps.length);
    if (els.sourceBadge) els.sourceBadge.textContent = run.tab_id === 'serial_dilution' ? t.ruleRun : t.loggedAgent;
    if (els.budgetSummary) els.budgetSummary.textContent = '';
    if (els.verdictPill) {
      const verified = run.fidelity?.status === 'matched' && Number.isFinite(run.score);
      els.verdictPill.hidden = state.stepIndex !== run.steps.length - 1;
      els.verdictPill.textContent = els.verdictPill.hidden ? '' : resultLabel(run);
      if (els.verdictPill.hidden) delete els.verdictPill.dataset.verdict;
      else els.verdictPill.dataset.verdict = verified ? (run.success ? 'pass' : 'fail') : 'limited';
    }
    if (els.scrubber) {
      els.scrubber.max = String(Math.max(0, run.steps.length - 1));
      els.scrubber.value = String(state.stepIndex);
      els.scrubber.disabled = run.steps.length <= 1;
    }
    if (els.btnStart) els.btnStart.disabled = state.stepIndex === 0;
    if (els.btnPrev) els.btnPrev.disabled = state.stepIndex === 0;
    if (els.btnNext) els.btnNext.disabled = state.stepIndex >= run.steps.length - 1;
    if (els.btnPlay) els.btnPlay.disabled = false;

    renderFindingCard(run, step);
    if (preview) {
      preview.showEvidence(els, step, state.lang === 'zh', localized(run.goal, state.lang));
      sync3dWorkcell(run, step);
      return;
    }
    renderTraceList(run, step);
    sync3dWorkcell(run, step);

    if (state.activeDataView === 'plate') {
      renderPlateView(run, step);
    } else if (state.activeDataView === 'readings') {
      renderReadingsView(run, step);
    } else if (state.activeDataView === 'occupancy') {
      renderOccupancyView(run, step);
    } else if (state.activeDataView === 'lineage') {
      renderLineageView(run, step);
    }
  }

  function clearStepSelection({ platePhase = 1 } = {}) {
    state.dispatchPhase = 1;
    state.platePhase = platePhase;
    state.l5SelectedAssay = 'auto';
    state.selectedPlateId = null;
    state.selectedWellId = null;
    state.selectedReadJobId = null;
    state.expandedReceiptStep = null;
    state.expandedCmdStep = null;
  }

  function showLoadStatus(status) {
    state.loadStatus = status;
    const waiting = status !== 'ready';
    const failed = status === 'failed';
    els.runState.hidden = !waiting;
    els.tabs.hidden = !state.manifest;
    els.sourceBadge.hidden = waiting;
    els.runMessage.textContent = failed ? ui().loadError : waiting ? ui().loadingRun : '';
    els.retry.hidden = !failed;
    els.retry.textContent = ui().retry;
    for (const tab of els.tabs.querySelectorAll('[role="tab"]')) tab.disabled = !state.manifest;
    els.speedBtn.disabled = waiting;
    if (!waiting) return;
    state.expandedCmdStep = null;
    state.expandedReceiptStep = null;
    state.traceCmdScopeKey = null;
    // Keep the other recording reachable when only one station is offline.
    els.variantBar.hidden = true;
    els.colourCards.hidden = true;
    if (els.opticsJumps) {
      els.opticsJumps.hidden = true;
      els.opticsJumps.replaceChildren();
    }
    els.opticsFilters.hidden = true;
    for (const key of ['layoutA', 'verdictPill', 'panelScale', 'canvas3d', 'pin']) {
      els[key].hidden = true;
    }
    releasePlatePlayer();
    if (state.l5NoteBar) state.l5NoteBar.hidden = true;
    if (state.l5Canvas) state.l5Canvas.hidden = true;
    if (state.l5Stage?.overlayWrap) state.l5Stage.overlayWrap.hidden = true;
    for (const key of ['btnStart', 'btnPrev', 'btnPlay', 'btnNext', 'scrubber', 'reset3d']) {
      els[key].disabled = true;
    }
    els.scrubber.max = '0';
    els.scrubber.value = '0';
    delete els.verdictPill.dataset.verdict;
    for (const key of ['sourceBadge', 'verdictPill', 'budgetSummary', 'clock', 'stepCounter',
      'loc3d', 'status3d', 'currentCommand', 'traceList', 'traceCount', 'sideTitle', 'sideSummary', 'sideStep',
      'sideRole', 'sidePlate', 'sideTime', 'sideDevice', 'sideTimeLapse', 'sideCalloutText',
      'dispatchPanel', 'panelLineage', 'panelReadings', 'panelPlate', 'panelOccupancy', 'panelScale']) {
      els[key]?.replaceChildren();
    }
  }

  async function selectTab(tabId, { resetStep = true, keepExplicitView = false } = {}) {
    const token = ++state.tabLoadToken;
    state.loadController?.abort();
    state.loadController = new AbortController();
    const { signal } = state.loadController;
    state.sceneLoadToken++;
    state.l5LoadToken++;
    stopPlayback();
    if (!allowsOriginalLayout(tabId)) state.preferOriginal = false;
    else if (state.activeTabId !== tabId) state.preferOriginal = true;
    state.activeTabId = tabId;
    state.l5Variant = 'adaptive';
    clearWorkcellFailure();
    state.dispatchReadout = null;
    if (resetStep) state.stepIndex = preview?.startIndex() ?? 0;
    if (!keepExplicitView && tabId in DEFAULT_DATA_VIEW) {
      state.activeDataView = DEFAULT_DATA_VIEW[tabId];
    }
    if (!isLineageTabSupported() && state.activeDataView === 'lineage') {
      state.activeDataView = DEFAULT_DATA_VIEW[tabId] || 'readings';
    }
    state.traceFilter = 'all';
    els.scope.setAttribute('aria-pressed', 'false');
    els.byCommand.setAttribute('aria-pressed', 'false');
    clearStepSelection();
    if (resetStep && isTimed()) state.dispatchPhase = 0;
    state.lineagePlateId = null;
    state.lineageWellId = null;
    state.lastScrolledKey = null;

    renderTabsTextAndSelection();
    // The first deep link arrives while the manifest hides the tab strip.
    // Measure only after the strip is visible, including a failed first load.
    showLoadStatus('loading');
    showSelectedTab();
    const route = new URLSearchParams(location.hash.slice('#replay='.length));
    const stamp = !resetStep && isTimed()
      ? route.get('t') ?? (route.has('step') ? null : '0') : null;
    if (stamp === null) syncUrlState();
    const tab = currentTab();
    try {
      if (tab?.kind === 'replay') {
        await ensureRunLoaded(activeRunId(), signal);
      } else if (isRecordedHall()) {
        await ensureL5RecordedLoaded(signal);
      } else if (tab?.id !== 'scale_pool' || tab.kind === 'recorded_hall') {
        throw new Error('Unsupported replay');
      }
      if (token !== state.tabLoadToken) return;
      showLoadStatus('ready');
      if (isTimed()) {
        if (stamp !== null && Number.isFinite(Number(stamp))) {
          setDispatchTime(activeRun(), Number(stamp), state.stepIndex);
        }
      }
      renderActiveRun();
      showSelectedTab();
      syncUrlState();
    } catch (error) {
      if (token !== state.tabLoadToken) return;
      console.warn('[replay-stage] Replay unavailable', error);
      showLoadStatus('failed');
    }
  }

  function selectDataView(viewName) {
    if (viewName === 'lineage' && !isLineageTabSupported()) return;
    if (state.activeDataView === viewName) return;
    state.activeDataView = viewName;
    renderActiveRun({ skip3dSync: isOptics() });
    syncUrlState();
  }

  function wireKeyboardTablist(container, selector, onChoose) {
    if (!container) return;
    container.addEventListener('keydown', (event) => {
      const items = Array.from(container.querySelectorAll(selector)).filter((el) => !el.hidden && !el.disabled);
      const idx = items.indexOf(document.activeElement);
      if (idx === -1) return;
      let next = idx;
      if (event.key === 'ArrowRight') next = (idx + 1) % items.length;
      else if (event.key === 'ArrowLeft') next = (idx - 1 + items.length) % items.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = items.length - 1;
      else return;
      event.preventDefault();
      items[next].focus();
      onChoose(items[next]);
    });
  }

  function wireControls() {
    ensureOpticsJumps();
    els.dispatchPanel.addEventListener('click', event => {
      if (isTimed() && event.target.closest('summary')) pausePlayback();
    });
    els.retry.addEventListener('click', () => {
      if (!state.manifest) loadManifest();
      else selectTab(state.activeTabId, { resetStep: false, keepExplicitView: true });
    });
    if (els.tabs) {
      els.tabs.querySelectorAll('[role="tab"]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const tid = btn.getAttribute('data-rs-tab');
          if (tid) selectTab(tid);
        });
      });
      wireKeyboardTablist(els.tabs, '[role="tab"]', (btn) => {
        const tid = btn.getAttribute('data-rs-tab');
        if (tid) selectTab(tid);
      });
    }

    els.viewBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const v = btn.getAttribute('data-rs-view');
        if (v) selectDataView(v);
      });
    });
    wireKeyboardTablist(els.viewBar, '[role="tab"]', (btn) => {
      const v = btn.getAttribute('data-rs-view');
      if (v) selectDataView(v);
    });

    for (const toggle of [els.scope, els.byCommand]) {
      toggle.addEventListener('click', () => {
        toggle.setAttribute('aria-pressed', String(toggle.getAttribute('aria-pressed') !== 'true'));
        renderActiveRun({skip3dSync:true});
      });
    }
    els.traceFilterBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const mode = btn.getAttribute('data-rs-filter');
        if (!mode || mode === state.traceFilter) return;
        state.traceFilter = mode;
        state.lastScrolledKey = null;
        renderActiveRun({ skip3dSync: isOptics() });
      });
    });

    els.btnStart?.addEventListener('click', () => {
      stopPlayback();
      state.stepIndex = 0;
      clearStepSelection();
      if (isTimed()) state.dispatchPhase = 0;
      renderActiveRun();
      syncUrlState();
    });
    els.btnPrev?.addEventListener('click', () => {
      stopPlayback();
      const previous = state.stepIndex;
      state.stepIndex = Math.max(0, previous - 1);
      clearStepSelection();
      if (isTimed() && previous === 0) state.dispatchPhase = 0;
      renderActiveRun();
      syncUrlState();
    });
    els.btnNext?.addEventListener('click', () => {
      const run = activeRun();
      if (!run) return;
      stopPlayback();
      if (!isTimed() || state.dispatchPhase === 1) {
        state.stepIndex = Math.min(run.steps.length - 1, state.stepIndex + 1);
      }
      clearStepSelection();
      renderActiveRun();
      syncUrlState();
    });
    els.btnPlay?.addEventListener('click', () => {
      togglePlayback();
    });
    els.speedBtn?.addEventListener('click', () => {
      toggleSpeed();
    });
    els.scrubber?.addEventListener('input', () => {
      stopPlayback();
      if (isTimed()) {
        const run = activeRun();
        if (!run) return;
        const previous = state.stepIndex;
        setDispatchTime(run, els.scrubber.valueAsNumber);
        if (state.stepIndex !== previous) renderActiveRun();
        else drawDispatchPhase();
        return;
      }
      state.stepIndex = Number(els.scrubber.value);
      clearStepSelection();
      renderActiveRun();
      syncUrlState();
    });
    els.scrubber?.addEventListener('change', () => {
      if (isTimed()) syncUrlState();
    });
    for (const button of [els.maglev, els.original]) {
      button.addEventListener('click', () => {
        if (!allowsOriginalLayout()) return;
        state.preferOriginal = button === els.original;
        renderActiveRun();
        syncUrlState();
      });
    }
    els.reset3d?.addEventListener('click', () => {
      if (isL53DActive()) {
        state.l5Stage?.resetView?.();
        return;
      }
      if (state.scene) resetWorkcellView(state.scene);
      state.scene?.drawSoon?.();
    });

    els.retry3d.addEventListener('click', () => {
      if (state.loadStatus !== 'ready' || els.retry3d.hidden) return;
      if (isRecordedHall()) {
        state.l5LostCanvas = null;
        state.l5Unavailable = false;
        state.l5ModulePromise = null;
      } else {
        clearWorkcellFailure();
      }
      renderActiveRun();
    });

    if (els.canvas3d) {
      els.canvas3d.addEventListener('webglcontextlost', (event) => {
        event.preventDefault();
        state.sceneLoadToken++;
        if (isPlateCell()) pausePlayback();
        releasePlatePlayer();
        state.sceneLost = true;
        state.sceneUnavailable = true;
        state.mapLoad = null;
        state.mountedLayoutKey = null;
        state.scene?.dispose();
        state.scene = null;
        if (state.loadStatus === 'ready' && !isRecordedHall()) renderActiveRun();
      });
      els.canvas3d.addEventListener('webglcontextrestored', () => {
        if (!state.sceneLost) return;
        state.sceneLost = false;
        state.sceneUnavailable = false;
        state.mapLoad = null;
        state.mountedLayoutKey = null;
        // Let Three.js restore its internal render state before the next mount.
        requestAnimationFrame(() => {
          if (state.loadStatus === 'ready' && !isRecordedHall()) renderActiveRun();
        });
      });
    }

    window.addEventListener('resize', () => {
      showSelectedTab();
      if (state.activeTabId === 'scale_pool' || isTimed()) {
        renderActiveRun();
        if (isL53DActive()) state.l5Stage?.resize?.();
        return;
      }
      if (state.scene && !els.canvas3d.hidden) {
        const refit = state.scene.isDefaultView();
        state.scene.resize();
        if (refit) resetWorkcellView(state.scene);
        projectStation();
        state.scene.drawSoon?.();
      }
    });

    window.addEventListener('hashchange', async () => {
      if (!state.manifest) return;
      if (readHashState()) {
        await selectTab(state.activeTabId, {
          resetStep: false,
          keepExplicitView: state.explicitViewFromHash,
        });
        revealLinkedData();
      }
    });

    reducedMotion.addEventListener('change', (event) => {
      if (event.matches) pausePlayback();
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) pausePlayback();
    });
  }

  function revealLinkedData() {
    if (state.explicitViewFromHash && state.activeDataView === 'lineage') {
      els.panelLineage?.closest('.rs-data-card')?.scrollIntoView({ block: 'center', behavior: 'instant' });
    }
  }

  async function loadManifest() {
    readHashState();
    renderStaticLabels();
    showLoadStatus('loading');
    try {
      const manifest = await fetchReplayJson('data/public-replays/manifest.json');
      if (!manifest?.runs || !Array.isArray(manifest.tabs) ||
          !Array.from(els.tabs.querySelectorAll('[data-rs-tab]')).every((btn) =>
            manifest.tabs.some((tab) => tab.id === btn.dataset.rsTab))) {
        throw new Error('Incomplete replay manifest');
      }
      state.manifest = manifest;
      await selectTab(state.activeTabId, { resetStep: false, keepExplicitView: state.explicitViewFromHash });
      revealLinkedData();
    } catch (error) {
      console.warn('[replay-stage] Manifest unavailable', error);
      showLoadStatus('failed');
    }
  }

  wireControls();
  const ready = loadManifest();

  return {
    ready,
    canSelect: () => Boolean(state.manifest),
    selectTab,
    pause: pausePlayback,
    setLang(lang) {
      state.lang = lang === 'zh' ? 'zh' : 'en';
      renderActiveRun();
      showSelectedTab();
    },
    focusActiveTab() {
      const activeTab = els.tabs?.querySelector('[role="tab"][aria-selected="true"]');
      activeTab?.focus({ preventScroll: true });
    },
  };
}
