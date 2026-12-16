// Sample lineage extraction and visualization built solely from completed public JSON receipts.
// Volumes reflect commanded dispense values from receipt.parameters.dispenses.

const TEXT = {
  en: {
    notice:
      'Select a well to trace its inputs. Arrows show transfers. Green values are the latest readings. Volumes are commands from completed steps.',
    plateSelect: 'Select plate for sample lineage',
    statsSummary: (s, w, t, r) =>
      `${s} ${s === 1 ? 'source' : 'sources'} · ${w} ${w === 1 ? 'well' : 'wells'} · ${t} commanded ${t === 1 ? 'transfer' : 'transfers'} · ${r} ${r === 1 ? 'readout' : 'readouts'}`,
    traceLabel: 'Trace well upstream:',
    clearTrace: 'Clear trace',
    stepShort: (n) => `Step ${n}`,
    volCmd: (v) => `${v} µL`,
    volMissing: 'vol n/a',
    inspectorTitle: (pid, wid) => `${pid} · ${wid}`,
    inspectorSources: 'Upstream sources',
    inspectorSourcesNone: 'None in completed receipts',
    inspectorAncestors: 'Upstream wells',
    inspectorAncestorsNone: 'Direct only',
    inspectorTransfersHeading: 'Commanded upstream transfers (public receipts)',
    inspectorTransfersEmpty: 'No completed dispense receipt targets this well up to the current step.',
    inspectorReadsHeading: 'Completed optical readouts for this well',
    inspectorReadsEmpty: 'No completed optical readout recorded for this well up to the current step.',
    badgeDirect: 'Direct',
    badgeUpstream: 'Upstream',
    badgeCommanded: 'commanded',
    badgeSaturated: 'Saturated',
    emptyPlateTitle: (pid, stepNum) =>
      `No completed dispense or readout receipts for plate ${pid} up to step ${stepNum}.`,
    emptyRunTitle: (stepNum) =>
      `No completed dispense or readout receipts recorded up to step ${stepNum}.`,
    switchPlateBtn: (pid) => `Inspect plate ${pid}`,
    jumpFirstBtn: (stepNum, total) => `Jump to first lineage step (${stepNum}/${total})`,
    warnUnattributedDispenses: (n) =>
      `${n} dispense receipt ${n === 1 ? 'entry' : 'entries'} lacked a plate_id in a multi-plate run and ${n === 1 ? 'was' : 'were'} omitted instead of guessed.`,
    warnUnattributedReads: (n) =>
      `${n} completed read ${n === 1 ? 'job' : 'jobs'} lacked a plate_id in a multi-plate run and ${n === 1 ? 'was' : 'were'} omitted instead of guessed.`,
    warnIncompleteDispenses: (n) =>
      `${n} dispense receipt ${n === 1 ? 'entry' : 'entries'} had missing source or target well fields and ${n === 1 ? 'was' : 'were'} omitted.`,
    warnMissingVolumes: (n) =>
      `${n} dispense receipt ${n === 1 ? 'entry' : 'entries'} omitted volume_ul and ${n === 1 ? 'is' : 'are'} labeled vol n/a.`,
    warnIncompleteReads: (n) =>
      `${n} completed read ${n === 1 ? 'job' : 'jobs'} had no public well list and ${n === 1 ? 'was' : 'were'} omitted.`,
    unsupportedNote:
      'Public sample lineage is only shown for recorded runs with explicit dispense and readout receipts.',
  },
  zh: {
    notice:
      '选择板孔追溯来源。箭头表示孔间转移，绿色数字为该孔最近读数。仅展示截至当前步的已完成公开回执，体积为指令值。',
    plateSelect: '选择样品谱系对应的微孔板',
    statsSummary: (s, w, t, r) =>
      `${s} 种来源 · ${w} 个孔位 · ${t} 次指令移液 · ${r} 次已完成读板`,
    traceLabel: '选择板孔追溯上游：',
    clearTrace: '清除追溯',
    stepShort: (n) => `第 ${n} 步`,
    volCmd: (v) => `${v} µL`,
    volMissing: '体积缺失',
    inspectorTitle: (pid, wid) => `${pid} · ${wid}`,
    inspectorSources: '上游试剂来源',
    inspectorSourcesNone: '当前已完成回执中无来源记录',
    inspectorAncestors: '上游传递孔',
    inspectorAncestorsNone: '仅直接加样',
    inspectorTransfersHeading: '上游指令移液记录（公开回执）',
    inspectorTransfersEmpty: '截至当前步，该孔尚无已完成的移液加样回执。',
    inspectorReadsHeading: '该孔已完成光学读数',
    inspectorReadsEmpty: '截至当前步，该孔尚无已完成的光学读数记录。',
    badgeDirect: '直接加样',
    badgeUpstream: '上游传递',
    badgeCommanded: '指令值',
    badgeSaturated: '饱和',
    emptyPlateTitle: (pid, stepNum) =>
      `截至第 ${stepNum} 步，微孔板 ${pid} 尚无已完成的移液或读数回执。`,
    emptyRunTitle: (stepNum) =>
      `截至第 ${stepNum} 步，尚无已完成的移液或读数回执。`,
    switchPlateBtn: (pid) => `查看 ${pid}`,
    jumpFirstBtn: (stepNum, total) => `跳至首个含谱系回执的步骤 (${stepNum}/${total})`,
    warnUnattributedDispenses: (n) =>
      `多板回放中有 ${n} 条移液回执缺少 plate_id，已跳过。`,
    warnUnattributedReads: (n) =>
      `多板回放中有 ${n} 条读板回执缺少 plate_id，已跳过。`,
    warnIncompleteDispenses: (n) =>
      `有 ${n} 条移液回执缺少来源或目标孔字段，已跳过。`,
    warnMissingVolumes: (n) =>
      `有 ${n} 条移液回执缺少 volume_ul 字段，已标注为体积缺失。`,
    warnIncompleteReads: (n) =>
      `有 ${n} 条已完成读板缺少公开孔位列表，已跳过。`,
    unsupportedNote:
      '仅在包含明确公开移液与读数回执的录制回放中展示样品谱系。',
  },
};

function nonEmptyString(val) {
  if (typeof val !== 'string') return null;
  const trimmed = val.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function escapeHtml(str) {
  return String(str ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function parseWellSortKey(wellId) {
  const m = /^([A-Za-z]+)(\d+)$/.exec(String(wellId || ''));
  if (!m) return { row: String(wellId || ''), col: 9999, raw: String(wellId || '') };
  return { row: m[1].toUpperCase(), col: Number.parseInt(m[2], 10), raw: String(wellId || '') };
}

function compareWells(a, b) {
  const ka = parseWellSortKey(a);
  const kb = parseWellSortKey(b);
  if (ka.row !== kb.row) return ka.row.localeCompare(kb.row);
  if (ka.col !== kb.col) return ka.col - kb.col;
  return ka.raw.localeCompare(kb.raw);
}

function formatReadModeShort(readJob) {
  if (readJob.mode === 'fluorescence') {
    const ex = readJob.excitationNm ?? '?';
    const em = readJob.emissionNm ?? '?';
    return `${ex}/${em} nm RFU`;
  }
  const wl = readJob.wavelengthNm ?? '?';
  return `${wl} nm OD`;
}

function formatReadMeasurement(m) {
  if (typeof m.value !== 'number' || !Number.isFinite(m.value)) {
    return m.status || 'n/a';
  }
  const unit = m.unit || '';
  if (unit === 'RFU') {
    return `${m.value.toLocaleString('en-US', { maximumFractionDigits: 1 })} RFU`;
  }
  return `${m.value.toFixed(4)}${unit ? ` ${unit}` : ''}`;
}

function collectKnownPlates(run) {
  const seen = new Set();
  const out = [];
  if (Array.isArray(run?.plates)) {
    for (const pid of run.plates) {
      const clean = nonEmptyString(pid);
      if (clean && !seen.has(clean)) {
        seen.add(clean);
        out.push(clean);
      }
    }
  }
  if (run?.initial_plates && typeof run.initial_plates === 'object') {
    for (const pid of Object.keys(run.initial_plates)) {
      const clean = nonEmptyString(pid);
      if (clean && !seen.has(clean)) {
        seen.add(clean);
        out.push(clean);
      }
    }
  }
  return out;
}

function escapeAttrSelector(val) {
  if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
    return CSS.escape(String(val));
  }
  return String(val).replaceAll('\\', '\\\\').replaceAll('"', '\\"');
}

export function isSupportedLineageRun(run) {
  if (!run || !Array.isArray(run.steps)) return false;
  if (run.tab_id === 'scale_pool' || run.kind === 'scripted_prototype') return false;
  if (run.id === 'l5_sirna_lnp_recorded' || run.task === 'l5_sirna_lnp_campaign_b') return false;
  if (Array.isArray(run.handoffs)) return false;
  return true;
}

export function findFirstLineageStepIndex(run) {
  if (!isSupportedLineageRun(run)) return -1;
  const knownPlates = collectKnownPlates(run);
  const uniqueFallback = knownPlates.length === 1 ? knownPlates[0] : null;
  for (let i = 0; i < run.steps.length; i++) {
    const step = run.steps[i];
    const receipt = step?.receipt;
    const stepOk = (step?.status === 'completed') && (receipt?.status === 'completed');
    if (!stepOk) continue;
    const stepPid = nonEmptyString(receipt?.plate_id) || nonEmptyString(step?.plate_id) || uniqueFallback;
    if (Array.isArray(receipt?.parameters?.dispenses)) {
      for (const d of receipt.parameters.dispenses) {
        const pid = nonEmptyString(d?.plate_id) || stepPid;
        const target = nonEmptyString(d?.well);
        const src = nonEmptyString(d?.source_well) || nonEmptyString(d?.stock);
        if (pid && target && src) return i;
      }
    }
    if (Array.isArray(step?.reads)) {
      for (const rd of step.reads) {
        if (!rd || !rd.job_id || rd.status !== 'completed') continue;
        const pid = nonEmptyString(rd.plate_id) || stepPid;
        const hasWells =
          (Array.isArray(rd.measurements) && rd.measurements.length > 0) ||
          (Array.isArray(rd.wells) && rd.wells.length > 0);
        if (pid && hasWells) return i;
      }
    }
  }
  return -1;
}

function finalizePlateGraph(plateId, raw) {
  const wells = Array.from(raw.wells).sort(compareWells);
  const wellIncomingMap = new Map(wells.map(w => [w, []]));
  const wellReadsMap = new Map(wells.map(w => [w, []]));
  for (const ev of raw.transfers) wellIncomingMap.get(ev.toWell).push(ev);
  for (const {measurements, ...job} of raw.reads) {
    for (const m of measurements) wellReadsMap.get(m.well).push({...job, ...m});
  }
  return {
    ...raw, plateId, wells, stocks: Array.from(raw.stocks), wellIncomingMap, wellReadsMap,
    hasData: raw.transfers.length > 0 || raw.reads.length > 0,
  };
}

export function buildSampleLineage(run, stepIndex) {
  if (!isSupportedLineageRun(run)) {
    return {
      supported: false,
      stepIndex: 0,
      stepNumber: 1,
      knownPlates: [],
      plateOrder: [],
      plates: {},
      hasAnyData: false,
      warnings: {
        unattributedDispenses: 0,
        unattributedReads: 0,
        incompleteDispenses: 0,
        missingVolumes: 0,
        incompleteReads: 0,
      },
    };
  }

  const maxIdx = Math.max(0, run.steps.length - 1);
  const clampedIdx = Math.max(0, Math.min(maxIdx, Number.isInteger(stepIndex) ? stepIndex : 0));
  const knownPlates = collectKnownPlates(run);
  const uniqueFallback = knownPlates.length === 1 ? knownPlates[0] : null;

  const rawByPlate = new Map();
  const ensurePlate = (pid) => {
    if (!rawByPlate.has(pid)) {
      rawByPlate.set(pid, {
        stocks: new Set(),
        wells: new Set(),
        transfers: [],
        reads: [],
      });
    }
    return rawByPlate.get(pid);
  };
  for (const pid of knownPlates) {
    ensurePlate(pid);
  }

  const warnings = {
    unattributedDispenses: 0,
    unattributedReads: 0,
    incompleteDispenses: 0,
    missingVolumes: 0,
    incompleteReads: 0,
  };

  const seenReadJobs = new Set();
  let seq = 0;

  for (let i = 0; i <= clampedIdx; i++) {
    const step = run.steps[i];
    if (!step || typeof step !== 'object') continue;
    const receipt = step.receipt && typeof step.receipt === 'object' ? step.receipt : null;
    const stepStatusOk = step.status === 'completed';
    const receiptStatusOk = receipt?.status === 'completed';
    if (!stepStatusOk || !receiptStatusOk) continue;

    const stepNumber = Number.isInteger(receipt?.step) ? receipt.step : i + 1;
    const stepPlateId = nonEmptyString(receipt?.plate_id) || nonEmptyString(step.plate_id);
    const tEnd = receipt?.t_end_s ?? step.t_end ?? null;

    // 1. Extract transfers strictly from receipt.parameters.dispenses
    const dispenses = receipt?.parameters?.dispenses;
    if (Array.isArray(dispenses)) {
      for (const d of dispenses) {
        if (!d || typeof d !== 'object') {
          warnings.incompleteDispenses += 1;
          continue;
        }
        const explicitPid = nonEmptyString(d.plate_id) || stepPlateId;
        const pid = explicitPid || uniqueFallback;
        if (!pid) {
          warnings.unattributedDispenses += 1;
          continue;
        }

        const stock = nonEmptyString(d.stock);
        const sourceWell = nonEmptyString(d.source_well);
        const targetWell = nonEmptyString(d.well);
        if (!targetWell || (Boolean(stock) === Boolean(sourceWell))) {
          warnings.incompleteDispenses += 1;
          continue;
        }

        const volumeUl = Number.isFinite(d.volume_ul) ? d.volume_ul : null;
        if (volumeUl === null) {
          warnings.missingVolumes += 1;
        }

        const bucket = ensurePlate(pid);

        const fromKind = sourceWell ? 'well' : 'stock';
        const fromId = sourceWell || stock;
        if (fromKind === 'stock') {
          bucket.stocks.add(fromId);
        } else {
          bucket.wells.add(fromId);
        }
        bucket.wells.add(targetWell);
        bucket.transfers.push({
          seq: ++seq,
          stepIndex: i,
          stepNumber,
          tEnd,
          plateId: pid,
          fromKind,
          fromId,
          toWell: targetWell,
          volumeUl,
        });
      }
    }

    // 2. Extract completed reads strictly from step.reads
    if (Array.isArray(step.reads)) {
      for (const rd of step.reads) {
        if (!rd || typeof rd !== 'object') continue;
        const jobId = nonEmptyString(rd.job_id);
        if (!jobId || rd.status !== 'completed') continue;

        const explicitPid = nonEmptyString(rd.plate_id) || stepPlateId;
        const pid = explicitPid || uniqueFallback;
        if (!pid) {
          warnings.unattributedReads += 1;
          continue;
        }

        const measurements = [];
        if (Array.isArray(rd.measurements) && rd.measurements.length > 0) {
          for (const m of rd.measurements) {
            const w = nonEmptyString(m?.well);
            if (!w) continue;
            const val =
              typeof m.value === 'number' && Number.isFinite(m.value)
                ? Number(m.value)
                : null;
            measurements.push({
              well: w,
              value: val,
              unit: nonEmptyString(m.unit) || (rd.mode === 'fluorescence' ? 'RFU' : 'OD'),
              status: nonEmptyString(m.status) || null,
            });
          }
        } else if (Array.isArray(rd.wells) && rd.wells.length > 0) {
          for (const wRaw of rd.wells) {
            const w = nonEmptyString(wRaw);
            if (!w) continue;
            measurements.push({
              well: w,
              value: null,
              unit: rd.mode === 'fluorescence' ? 'RFU' : 'OD',
              status: null,
            });
          }
        }

        if (!measurements.length) {
          warnings.incompleteReads += 1;
          continue;
        }

        const key = JSON.stringify([pid, jobId]);
        if (seenReadJobs.has(key)) continue;
        seenReadJobs.add(key);
        const bucket = ensurePlate(pid);

        for (const m of measurements) {
          bucket.wells.add(m.well);
        }
        bucket.reads.push({
          jobId,
          plateId: pid,
          stepIndex: i,
          stepNumber,
          mode: nonEmptyString(rd.mode) || 'absorbance',
          wavelengthNm: rd.wavelength_nm ?? null,
          excitationNm: rd.excitation_nm ?? null,
          emissionNm: rd.emission_nm ?? null,
          gain: rd.gain ?? null,
          measurements,
        });
      }
    }
  }

  const plateOrder = Array.from(rawByPlate.keys());
  const plates = Object.create(null);
  let hasAnyData = false;
  for (const pid of plateOrder) {
    const graph = finalizePlateGraph(pid, rawByPlate.get(pid));
    plates[pid] = graph;
    if (graph.hasData) hasAnyData = true;
  }

  return {
    supported: true,
    stepIndex: clampedIdx,
    stepNumber: Number.isInteger(run.steps[clampedIdx]?.receipt?.step)
      ? run.steps[clampedIdx].receipt.step
      : clampedIdx + 1,
    knownPlates,
    plateOrder,
    plates,
    hasAnyData,
    warnings,
  };
}

export function traceWellUpstream(plate, wellId) {
  if (!plate?.wells.includes(wellId)) return null;
  // Walk back through the actual dispense order, including transfers within a
  // single receipt. Later additions to a source cannot reach a previous draw.
  const wells = new Set([wellId]);
  const stocks = new Set();
  const events = [];
  for (let i = plate.transfers.length - 1; i >= 0; i--) {
    const event = plate.transfers[i];
    if (!wells.has(event.toWell)) continue;
    events.push(event);
    if (event.fromKind === 'well') wells.add(event.fromId);
    else stocks.add(event.fromId);
  }
  wells.delete(wellId);
  return {
    plateId: plate.plateId, wellId, wellReads: plate.wellReadsMap.get(wellId),
    ancestorWells: [...wells].reverse(), upstreamStocks: [...stocks],
    upstreamEvents: events.reverse(),
  };
}

function stockName(id, lang) {
  const labels = {water: '水', dye: '染料', sample: '样品'};
  return lang === 'zh' && Object.hasOwn(labels, id) ? labels[id] : id;
}

// Put each direct input above its destination. Only adjacent transfers get a
// horizontal arrow. Cross-row and branching inputs retain their source IDs.
function wellRows(plate, trace, lang) {
  const rows = new Map();
  for (const well of plate.wells) {
    const row = parseWellSortKey(well).row;
    if (!rows.has(row)) rows.set(row, []);
    rows.get(row).push(well);
  }
  return [...rows.values()].map(wells => {
    const cells = wells.map((well, index) => {
      const incoming = plate.wellIncomingMap.get(well);
      const adjacent = e => e.fromKind === 'well' && e.fromId === wells[index - 1];
      const sources = incoming.filter(e => !adjacent(e)).map(e =>
        e.fromKind === 'stock' ? stockName(e.fromId, lang) : e.fromId);
      const direct = [...new Set(sources)].join(' + ');
      const linked = incoming.some(adjacent);
      const reads = plate.wellReadsMap.get(well);
      const latest = reads.at(-1);
      const selected = trace?.wellId === well;
      const classes = ['sl-well-chip'];
      if (selected) classes.push('is-active');
      if (trace?.ancestorWells.includes(well)) classes.push('is-upstream');
      if (linked) classes.push('is-linked');
      const title = incoming.map(e => e.fromId + ' → ' + well).join(', ');
      return `<button type="button" class="${classes.join(' ')}" data-sl-well-chip="${escapeHtml(well)}"
        title="${escapeHtml(title || well)}" aria-pressed="${selected}">
        <span class="sl-input">${escapeHtml(direct)}</span>
        <strong>${escapeHtml(well)}</strong>
        <span class="sl-output">${latest ? escapeHtml(formatReadMeasurement(latest)) : ''}</span>
      </button>`;
    });
    return `<div class="sl-row">${cells.join('')}</div>`;
  }).join('');
}

function buildInspectorHtml(trace, lang) {
  const t = TEXT[lang] || TEXT.en;

  const sourcesHtml = trace.upstreamStocks.length
    ? trace.upstreamStocks.map((st) => `<span class="sl-pill sl-pill--stock">${escapeHtml(stockName(st, lang))}</span>`).join('')
    : `<span class="sl-muted">${escapeHtml(t.inspectorSourcesNone)}</span>`;

  const ancestorsHtml = trace.ancestorWells.length
    ? trace.ancestorWells.map((w) => `<span class="sl-pill sl-pill--well">${escapeHtml(w)}</span>`).join('')
    : `<span class="sl-muted">${escapeHtml(t.inspectorAncestorsNone)}</span>`;

  const transfersHtml = trace.upstreamEvents.length
    ? `<ol class="sl-event-list">
        ${trace.upstreamEvents
          .map((ev) => {
            const isDirect = ev.toWell === trace.wellId;
            const volStr = ev.volumeUl !== null ? t.volCmd(ev.volumeUl) : t.volMissing;
            const kindBadge = isDirect ? t.badgeDirect : t.badgeUpstream;
            return `
              <li class="sl-event-item${isDirect ? ' is-direct' : ''}">
                <span class="sl-event-step">${escapeHtml(t.stepShort(ev.stepNumber))}</span>
                <span class="sl-event-flow"><code>${escapeHtml(ev.fromKind === 'stock' ? stockName(ev.fromId, lang) : ev.fromId)}</code> → <code>${escapeHtml(ev.toWell)}</code></span>
                <span class="sl-event-vol"><code>${escapeHtml(volStr)}</code> <em>(${escapeHtml(t.badgeCommanded)})</em></span>
                <span class="sl-event-tag${isDirect ? ' is-direct' : ''}">${escapeHtml(kindBadge)}</span>
              </li>
            `;
          })
          .join('')}
      </ol>`
    : `<p class="sl-muted sl-section-empty">${escapeHtml(t.inspectorTransfersEmpty)}</p>`;

  const readsHtml = trace.wellReads.length
    ? `<ul class="sl-read-list">
        ${trace.wellReads
          .map((r) => {
            const isSat = r.status === 'saturated';
            return `
              <li class="sl-read-item${isSat ? ' is-sat' : ''}">
                <span class="sl-event-step">${escapeHtml(t.stepShort(r.stepNumber))}</span>
                <span class="sl-read-job"><code>${escapeHtml(r.jobId)}</code> · ${escapeHtml(formatReadModeShort(r))}</span>
                <span class="sl-read-val"><code>${escapeHtml(formatReadMeasurement(r))}</code>${isSat ? ` <strong class="sl-sat-tag">${escapeHtml(t.badgeSaturated)}</strong>` : ''}</span>
              </li>
            `;
          })
          .join('')}
      </ul>`
    : `<p class="sl-muted sl-section-empty">${escapeHtml(t.inspectorReadsEmpty)}</p>`;

  return `
    <div class="sl-inspector-head">
      <div class="sl-inspector-id">
        <strong>${escapeHtml(t.inspectorTitle(trace.plateId, trace.wellId))}</strong>
      </div>
      <button type="button" class="rs-chip-btn sl-clear-btn" data-sl-clear>${escapeHtml(t.clearTrace)}</button>
    </div>
    <div class="sl-inspector-summary">
      <div class="sl-meta-row">
        <span class="sl-meta-label">${escapeHtml(t.inspectorSources)}:</span>
        <span class="sl-meta-pills">${sourcesHtml}</span>
      </div>
      <div class="sl-meta-row">
        <span class="sl-meta-label">${escapeHtml(t.inspectorAncestors)}:</span>
        <span class="sl-meta-pills">${ancestorsHtml}</span>
      </div>
    </div>
    <div class="sl-inspector-cols">
      <div class="sl-inspector-col">
        <h3 class="sl-subhead">${escapeHtml(t.inspectorTransfersHeading)}</h3>
        ${transfersHtml}
      </div>
      <div class="sl-inspector-col">
        <h3 class="sl-subhead">${escapeHtml(t.inspectorReadsHeading)}</h3>
        ${readsHtml}
      </div>
    </div>
  `;
}

function buildWarningsHtml(lineage, lang) {
  const t = TEXT[lang] || TEXT.en;
  const items = [];
  const w = lineage.warnings;
  if (w.unattributedDispenses > 0) items.push(t.warnUnattributedDispenses(w.unattributedDispenses));
  if (w.unattributedReads > 0) items.push(t.warnUnattributedReads(w.unattributedReads));
  if (w.incompleteDispenses > 0) items.push(t.warnIncompleteDispenses(w.incompleteDispenses));
  if (w.missingVolumes > 0) items.push(t.warnMissingVolumes(w.missingVolumes));
  if (w.incompleteReads > 0) items.push(t.warnIncompleteReads(w.incompleteReads));
  if (!items.length) return '';

  const parts = [];
  if (items.length) {
    parts.push(
      `<ul class="sl-warning-list">${items.map((msg) => `<li>${escapeHtml(msg)}</li>`).join('')}</ul>`
    );
  }
  return `<div class="sl-notes-box">${parts.join('')}</div>`;
}

export function renderSampleLineagePanel(
  container,
  {
    run,
    stepIndex,
    lang = 'en',
    selectedPlateId = null,
    selectedWellId = null,
    onSelectPlate = () => {},
    onSelectWell = () => {},
    onJumpStep = null,
    restoreFocus = null,
  }
) {
  if (!container) return { plateId: null, wellId: null };
  const t = TEXT[lang] || TEXT.en;
  const lineage = buildSampleLineage(run, stepIndex);

  if (!lineage.supported) {
    container.innerHTML = `<div class="rs-empty-panel"><p>${escapeHtml(t.unsupportedNote)}</p></div>`;
    return { plateId: null, wellId: null };
  }

  const plateOrder = lineage.plateOrder;
  const stepPlate = nonEmptyString(run?.steps?.[lineage.stepIndex]?.plate_id);
  let activePlateId = selectedPlateId && plateOrder.includes(selectedPlateId) ? selectedPlateId : null;
  if (!activePlateId) {
    if (stepPlate && plateOrder.includes(stepPlate)) {
      activePlateId = stepPlate;
    } else {
      const firstWithData = plateOrder.find((pid) => lineage.plates[pid]?.hasData);
      activePlateId = firstWithData || plateOrder[0] || null;
    }
  }

  const plateGraph = activePlateId ? lineage.plates[activePlateId] : null;
  const validWellId =
    plateGraph && selectedWellId && plateGraph.wells.includes(selectedWellId) ? selectedWellId : null;
  const trace = validWellId ? traceWellUpstream(plateGraph, validWellId) : null;

  const plateSwitchHtml =
    plateOrder.length > 1
      ? `<div class="rs-plate-switch" role="group" aria-label="${escapeHtml(t.plateSelect)}">
          ${plateOrder
            .map(
              (pid) =>
                `<button type="button" class="rs-chip-btn${pid === activePlateId ? ' is-active' : ''}" data-sl-plate="${escapeHtml(pid)}" aria-pressed="${String(pid === activePlateId)}">${escapeHtml(pid)}</button>`
            )
            .join('')}
         </div>`
      : activePlateId
        ? `<span class="rs-plate-id-pill">${escapeHtml(activePlateId)}</span>`
        : '';

  const warningsHtml = buildWarningsHtml(lineage, lang);

  if (!plateGraph || !plateGraph.hasData) {
    const otherWithData = plateOrder.find((pid) => pid !== activePlateId && lineage.plates[pid]?.hasData);
    const firstIdx = findFirstLineageStepIndex(run);
    const emptyMsg = activePlateId
      ? t.emptyPlateTitle(activePlateId, lineage.stepNumber)
      : t.emptyRunTitle(lineage.stepNumber);

    let actionBtn = '';
    if (otherWithData) {
      actionBtn = `<button type="button" class="rs-action-pill" data-sl-plate="${escapeHtml(otherWithData)}">${escapeHtml(t.switchPlateBtn(otherWithData))}</button>`;
    } else if (firstIdx >= 0 && firstIdx > lineage.stepIndex && typeof onJumpStep === 'function') {
      actionBtn = `<button type="button" class="rs-action-pill" data-sl-jump="${firstIdx}">${escapeHtml(t.jumpFirstBtn(firstIdx + 1, run.steps.length))}</button>`;
    }

    container.innerHTML = `
      <p class="sl-notice">${escapeHtml(t.notice)}</p>
      ${plateSwitchHtml ? `<div class="sl-head-bar"><div class="sl-head-left">${plateSwitchHtml}</div></div>` : ''}
      ${warningsHtml}
      <div class="rs-empty-panel sl-empty-panel">
        <p>${escapeHtml(emptyMsg)}</p>
        ${actionBtn}
      </div>
    `;

    container.querySelectorAll('[data-sl-plate]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const pid = btn.getAttribute('data-sl-plate');
        if (pid) onSelectPlate(pid);
      });
    });
    const jumpBtn = container.querySelector('[data-sl-jump]');
    if (jumpBtn && typeof onJumpStep === 'function') {
      jumpBtn.addEventListener('click', () => {
        onJumpStep(Number(jumpBtn.getAttribute('data-sl-jump')));
      });
    }
    return { plateId: activePlateId, wellId: null };
  }

  const statsText = t.statsSummary(
    plateGraph.stocks.length,
    plateGraph.wells.length,
    plateGraph.transfers.length,
    plateGraph.reads.length
  );

  const inspectorHtml = trace ? buildInspectorHtml(trace, lang) : "";

  container.innerHTML = `
    <p class="sl-notice">${escapeHtml(t.notice)}</p>
    <div class="sl-head-bar">
      <div class="sl-head-left">
        ${plateSwitchHtml}
        <span class="sl-stats">${escapeHtml(statsText)}</span>
      </div>
    </div>
    ${warningsHtml}
    <div class="sl-well-chips" role="group" aria-label="${escapeHtml(t.traceLabel)}">
      ${wellRows(plateGraph, trace, lang)}
    </div>
    <div class="sl-inspector" aria-live="polite" ${trace ? "" : "hidden"}>
      ${inspectorHtml}
    </div>
  `;

  container.querySelectorAll('[data-sl-plate]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const pid = btn.getAttribute('data-sl-plate');
      if (pid) onSelectPlate(pid);
    });
  });

  const handleWellToggle = (wid) => {
    const nextWell = wid === validWellId ? null : wid;
    onSelectWell(nextWell, { wellId: wid });
  };

  container.querySelectorAll('[data-sl-well-chip]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const wid = btn.getAttribute('data-sl-well-chip');
      if (wid) handleWellToggle(wid);
    });
  });

  const chipStrip = container.querySelector('.sl-well-chips');
  if (chipStrip) {
    chipStrip.addEventListener('keydown', (event) => {
      const chips = Array.from(chipStrip.querySelectorAll('[data-sl-well-chip]'));
      const idx = chips.indexOf(document.activeElement);
      if (idx === -1) return;
      let next = idx;
      if (event.key === 'ArrowRight') next = (idx + 1) % chips.length;
      else if (event.key === 'ArrowLeft') next = (idx - 1 + chips.length) % chips.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = chips.length - 1;
      else return;
      event.preventDefault();
      chips[next].focus();
    });
  }

  container.querySelectorAll('[data-sl-clear]').forEach((btn) => {
    btn.addEventListener('click', () => {
      onSelectWell(null, { wellId: validWellId });
    });
  });

  container.onkeydown = (event) => {
    if (event.key === 'Escape' && validWellId) {
      event.preventDefault();
      onSelectWell(null, { wellId: validWellId });
    }
  };

  if (restoreFocus?.wellId) {
    const escaped = escapeAttrSelector(restoreFocus.wellId);
    const selector = `[data-sl-well-chip="${escaped}"]`;
    const target = container.querySelector(selector);
    target?.focus?.({ preventScroll: true });
    if (target && chipStrip) {
      const box = target.getBoundingClientRect();
      const frame = chipStrip.getBoundingClientRect();
      if (box.right > frame.right || box.left < frame.left) chipStrip.scrollLeft += box.left - frame.left - 6;
    }
  }

  return { plateId: activePlateId, wellId: validWellId };
}
