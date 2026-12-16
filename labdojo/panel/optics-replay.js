// Only observations whose jobs have finished may be shown, even when scrubbing backwards.
export const OPTICS_ID = 'foundry_optics';
const seats = { rgb_imager: 'D1-06', absorbance_reader: 'D1-01', plate_shaker: 'B1-07' };
const actions = {
  SCAN: ['balance', 'arm_transfer', 'image'],
  MIX: ['arm_transfer', 'maglev_handoff', 'mix'],
  READ: ['arm_transfer', 'read'],
  RECHECK: ['arm_transfer', 'read'],
  ACCEPT: ['arm_transfer'],
  HOLD: ['arm_transfer'],
};
const fields = Array.from({length: 8}, (_, i) => 'A' + (i + 1));
const lots = Array.from({length: 8}, (_, i) => 'P' + (i + 1));
const closed = d => d?.action === 'ACCEPT' || d?.action === 'HOLD';
const nonnegative = x => Number.isFinite(x) && x >= 0;
const numericRow = row => fields.every(k => nonnegative(row?.[k]));

const legacyShim = ['panel', 'py'].join('.');
const validCliList = cmds => Array.isArray(cmds) && cmds.length > 0 &&
  cmds.every(c => typeof c === 'string' && c.startsWith('labdojo ') && !c.includes(legacyShim));

export function validOptics(run, entry) {
  const tol = 1e-5;
  if (![run, entry].every(r => r?.kind === 'recorded_optics' && r.task === 'foundry_optics_v3' &&
      r.command_interface === 'labdojo_cli' && r.agent === 'cli_qc_policy' &&
      r.scored === false && r.physics_kernel_coupled === true &&
      r.provenance === 'recorded' && r.sample === 'synthetic_dye' &&
      r.world_backend === 'legacy' && r.clock === 'IntegratedClock' &&
      r.visual_motion === 'recorded_kinematics' && r.local_handling === 'recorded_rail_arm' &&
      r.mechanical_schema_version === 1 &&
      !('score' in r || 'success' in r || 'reward' in r)) ||
      !nonnegative(run.limits?.max_blue_gap_dn) || !nonnegative(run.limits?.max_od_error) ||
      !Array.isArray(run.decisions) || !lots.every(p => numericRow(run.references?.[p])) ||
      Math.abs(run.duration_s - (run.steps.at(-1)?.t_end_s ?? -1)) > tol) return false;
  const ids = new Set();
  let next = 0, plate = 0, clock = 0, operations = 0, handlings = 0;
  for (const [turn, cmd] of run.decisions.entries()) {
    if (!Number.isInteger(cmd.before_step) || !lots.includes(cmd.plate) ||
        typeof cmd.action !== 'string' || !(closed(cmd) || Object.hasOwn(actions, cmd.action)) ||
        cmd.before_step !== next || Math.abs(cmd.at_s - clock) > tol || cmd.plate !== lots[plate] ||
        !validCliList(cmd.cli_commands)) return false;
    if (closed(cmd)) {
      const priorRead = run.steps.slice(0, next).reverse().find(s => s.lot === cmd.plate && s.kind === 'operation');
      if (priorRead?.action !== 'read') return false;
      plate++;
      if (run.steps[next]?.turn !== turn) continue;
    }
    const first = next;
    while (next < run.steps.length && run.steps[next].turn === turn) {
      const s = run.steps[next++];
      if (!actions[cmd.action]?.includes(s.action) || s.lot !== cmd.plate ||
          s.status !== 'completed' || Math.abs(s.t_start_s - clock) > tol || s.t_end_s <= clock ||
          !s.job_id || ids.has(s.job_id) || s.carrier_id !== (s.action === 'balance' ? null : s.lot) ||
          !validCliList(s.cli_commands)) return false;
      ids.add(s.job_id);
      clock = s.t_end_s;
      if (s.kind === 'operation') {
        operations++;
        if (!s.seat || seats[s.asset] !== s.seat || s.island !== s.seat.slice(0, 2)) return false;
        if (s.action === 'image' && (s.asset !== 'rgb_imager' || !fields.includes(s.well) ||
            !nonnegative(s.gap_dn) || s.rows?.length !== 8 || !s.rows.every(r => /^[a-f0-9]{48}$/.test(r)))) return false;
        if (s.action === 'read' && (s.asset !== 'absorbance_reader' || !numericRow(s.od))) return false;
        if (s.action === 'balance' && (s.asset !== 'rgb_imager' || !s.calibrated)) return false;
        if (s.action === 'mix' && s.asset !== 'plate_shaker') return false;
      } else if (s.kind === 'handling') {
        handlings++;
        if (s.action !== 'arm_transfer' || s.asset !== 'pf400_z750') return false;
      } else {
        const h = s.maglev_handoff;
        if (s.kind !== 'transport' || s.asset !== 'planar_motor_platform' || s.action !== 'maglev_handoff' ||
            !['B1D1','D1B1'].includes(h?.src_island + h?.dst_island) ||
            Math.abs(h.duration_s - (clock - s.t_start_s)) > 1e-4) return false;
      }
    }
    if (next === first) return false;
  }
  const hasSubmit = list => Array.isArray(list) && list.some(c => c.startsWith('labdojo submit '));
  if (!hasSubmit(run.decisions.at(-1)?.cli_commands) || !hasSubmit(run.steps.at(-1)?.cli_commands)) return false;
  return plate === lots.length && next === run.steps.length && operations >= 100 &&
    [entry, run].every(r => r.counts.operation === operations && r.counts.handling === handlings &&
      r.counts.transport === next - operations - handlings);
}

function el(tag, name, value) {
  const node = document.createElement(tag);
  node.className = name;
  if (value != null) node.textContent = value;
  return node;
}

function endpointLabel(zh, ep) {
  if (!ep) return '';
  if (ep.kind === 'rack') return zh ? 'D1 板架' : 'D1 rack';
  if (ep.kind === 'dock') return ep.id ? ep.id.replace('.maglev_dock', zh ? ' 泊位' : ' dock') : 'Dock';
  const names = {
    rgb_imager: zh ? '成像仪' : 'RGB imager',
    absorbance_reader: zh ? '读板仪' : 'Reader',
    plate_shaker: zh ? '振荡器' : 'Shaker',
  };
  return names[ep.asset || ep.id] || ep.id || '';
}

function choose(zh, step) {
  const route = step.maglev_handoff;
  if (route) return zh ? `磁浮转运 ${route.src_island} → ${route.dst_island}` : `Maglev ${route.src_island} → ${route.dst_island}`;
  if (step.kind === 'handling' || step.action === 'arm_transfer') {
    const src = endpointLabel(zh, step.source);
    const dst = endpointLabel(zh, step.target);
    return src && dst ? `${src} → ${dst}` : (zh ? 'PF400 导轨抓放' : 'PF400 arm transfer');
  }
  if (step.action === 'balance') return zh ? '校准相机白平衡' : 'Calibrate white balance';
  if (step.action === 'read') return zh ? '读取 8 个色块的吸光度' : 'Read all 8 absorbances';
  if (step.action === 'mix') return zh ? '振荡混匀整板' : 'Mix the colour plate';
  return zh ? `拍摄 ${step.well} 色块` : `Image field ${step.well}`;
}

function isOpticsTurning(s) {
  return s.action === 'balance' || s.action === 'maglev_handoff' ||
    s.action === 'mix' || s.action === 'read' ||
    (s.kind === 'handling' && s.target?.kind === 'rack');
}

function opticsDeviceLabel(zh, s) {
  if (s.asset === 'rgb_imager') return zh ? 'RGB 成像仪 · D1-06' : 'RGB Imager · D1-06';
  if (s.asset === 'pf400_z750') return `PreciseFlex 400 (${s.island || 'D1'})`;
  if (s.asset === 'planar_motor_platform') return zh ? '平面磁浮主干' : 'Planar Maglev Spine';
  if (s.asset === 'plate_shaker') return zh ? '微孔板振荡器 · B1-07' : 'Plate Shaker · B1-07';
  if (s.asset === 'absorbance_reader') return zh ? '吸光度读板仪 · D1-01' : 'Absorbance Reader · D1-01';
  return s.seat ? `${s.asset} · ${s.seat}` : (s.asset || '');
}

function traceTitleForStep(run, s, settled, zh) {
  if (s.action === 'read') {
    if (settled && run.decisions[s.turn]?.action === 'RECHECK') {
      return zh ? '复测吸光度' : 'Recheck absorbance';
    }
    return zh ? '读取 8 个色块的吸光度' : 'Read all 8 absorbances';
  }
  if (s.action === 'mix' && !settled) {
    return zh ? '振荡器处理整板' : 'Shake colour plate';
  }
  return choose(zh, s);
}

function traceBadgeForStep(run, s, settled, zh) {
  if (!isOpticsTurning(s)) return null;
  if (settled) {
    const dec = run.decisions[s.turn]?.action;
    if (s.action === 'maglev_handoff' && dec === 'MIX' && s.maglev_handoff?.src_island === 'D1') {
      return { chip: 'decision', text: zh ? '决策 · 转去混匀' : 'Decision · Mix on B1' };
    }
    if (s.action === 'read' && dec === 'RECHECK') {
      return { chip: 'decision', text: zh ? '决策 · 复测' : 'Decision · Recheck' };
    }
    if (s.kind === 'handling' && s.target?.kind === 'rack') {
      if (dec === 'HOLD') return { chip: 'decision', text: zh ? '决策 · 留检' : 'Decision · Held' };
      if (dec === 'ACCEPT') return { chip: 'decision', text: zh ? '决策 · 通过' : 'Decision · Accepted' };
    }
  }
  return { chip: 'milestone', text: zh ? '关键节点' : 'Milestone' };
}

function mountLabel(zh, mount) {
  if (!mount) return zh ? '未知位置' : 'Unknown';
  if (mount.startsWith('rack:')) {
    const slot = mount.split('.').at(-1);
    return zh ? `D1 板架 · ${slot}` : `D1 rack · ${slot}`;
  }
  if (mount.startsWith('dock:')) {
    const island = mount.slice(5).split('.')[0];
    return zh ? `${island} 磁浮泊位` : `${island} maglev dock`;
  }
  const station = mount.startsWith('station:') ? mount.slice(8) : mount;
  const names = {
    rgb_imager: zh ? 'D1-06 成像仪' : 'D1-06 RGB imager',
    absorbance_reader: zh ? 'D1-01 读板仪' : 'D1-01 Reader',
    plate_shaker: zh ? 'B1-07 振荡器' : 'B1-07 Shaker',
  };
  return names[station] || station;
}

function quickJumpTargets(run) {
  const specs = [
    { key: 'arm', idx: run.steps.findIndex(s => s.kind === 'handling'), zh: 'PF400 搬板', en: 'PF400 arm' },
    { key: 'maglev', idx: run.steps.findIndex(s => s.kind === 'transport'), zh: '磁浮跨区', en: 'Maglev D1→B1' },
    { key: 'mix', idx: run.steps.findIndex(s => s.action === 'mix'), zh: 'B1 混匀', en: 'B1 mix' },
    { key: 'read', idx: run.steps.findIndex(s => s.lot === 'P1' && s.action === 'read'), zh: '读板核对', en: 'Reader' },
  ];
  return specs.filter(item => item.idx >= 0);
}

function renderQuickJumps(els, run, step, zh, seek) {
  const bar = els.opticsJumps;
  if (!bar) return;
  bar.setAttribute('aria-label', zh ? '快捷轨迹跳转' : 'Quick trajectory jumps');
  const items = quickJumpTargets(run);
  if (bar.dataset.run !== run.id || bar.childElementCount !== items.length) {
    bar.dataset.run = run.id;
    bar.replaceChildren(...items.map(item => {
      const btn = el('button', 'rs-optics-jump-btn');
      btn.type = 'button';
      btn.dataset.rsJump = item.key;
      btn.dataset.rsStep = String(item.idx);
      btn.addEventListener('click', () => seek(item.idx, 0.5));
      return btn;
    }));
  }
  items.forEach((item, i) => {
    const btn = bar.children[i];
    if (!btn) return;
    btn.textContent = `${zh ? item.zh : item.en} (${item.idx + 1})`;
    const active = step.index === item.idx;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
}

function renderPlateControls(els, run, step, zh, seek) {
  const strip = els.colourCards;
  strip.setAttribute('aria-label', zh ? '选择色板' : 'Choose colour plate');
  if (!strip.childElementCount) {
    for (const lot of lots) {
      const btn = el('button', 'rs-variant-btn', lot);
      btn.type = 'button';
      btn.addEventListener('click', () => seek(run.steps.findIndex(s => s.lot === lot), 0));
      strip.append(btn);
    }
  }
  for (const b of strip.children) {
    b.classList.toggle('is-active', b.textContent === step.lot);
    b.setAttribute('aria-pressed', String(b.textContent === step.lot));
  }
  renderQuickJumps(els, run, step, zh, seek);
}

function renderOpticsTraceList(els, run, step, done, zh, seek, traceFilter) {
  const filter = traceFilter === 'instrument' || traceFilter === 'turning' ? traceFilter : 'all';
  const sets = {
    all: run.steps,
    instrument: run.steps.filter(s => s.kind === 'operation'),
    turning: run.steps.filter(isOpticsTurning),
  };
  const total = run.steps.length;
  els.traceHeading.textContent = zh ? '逐步轨迹' : 'Step-by-Step Trace';
  els.traceCount.textContent = `${step.index + 1} / ${total}`;
  (els.traceFilterBtns || []).forEach(btn => {
    const mode = btn.dataset.rsFilter;
    const on = mode === filter;
    btn.classList.toggle('is-active', on);
    btn.setAttribute('aria-pressed', String(on));
    btn.textContent = mode === 'turning'
      ? (zh ? `关键步 ${sets.turning.length}` : `Key steps (${sets.turning.length})`)
      : mode === 'instrument'
        ? (zh ? `仅仪器 ${sets.instrument.length}` : `Instruments (${sets.instrument.length})`)
        : (zh ? `全部 ${total}` : `All (${total})`);
  });
  const matches = sets[filter];
  const pinned = !matches.includes(step);
  const items = pinned ? [...matches, step] : matches;
  const focusedStep = els.traceList.contains(document.activeElement)
    ? document.activeElement.getAttribute('data-rs-step')
    : null;
  const rows = items.map(s => {
    const i = s.index;
    const future = i > step.index;
    const selected = i === step.index;
    const settled = i < step.index || (selected && done);
    const badge = traceBadgeForStep(run, s, settled, zh);
    const transfer = s.kind === 'transport' || s.kind === 'handling';
    const cls = [
      'rs-trace-item',
      future && 'is-future',
      selected && 'is-active',
      transfer && 'is-transfer',
      badge && `is-${badge.chip}`,
    ].filter(Boolean).join(' ');
    const li = el('li', cls);
    li.dataset.rsTraceIdx = String(i);
    const dot = el('span', 'rs-trace-dot');
    dot.setAttribute('aria-hidden', 'true');
    const entry = el('div', 'rs-trace-entry');
    const btn = el('button', 'rs-trace-btn');
    btn.type = 'button';
    btn.dataset.rsStep = String(i);
    btn.setAttribute('aria-current', selected ? 'step' : 'false');
    const prefix = selected && pinned ? (zh ? '当前步骤 · ' : 'Current · ') : '';
    const title = el('span', 'rs-trace-title', `${prefix}${i + 1}. ${traceTitleForStep(run, s, settled, zh)}`);
    const meta = el('span', 'rs-trace-meta');
    if (s.carrier_id) {
      const plateTag = el('span', 'rs-plate-tag', s.carrier_id);
      plateTag.dataset.plate = s.carrier_id.toLowerCase();
      meta.append(plateTag);
    }
    meta.append(el('span', 'rs-trace-dev', opticsDeviceLabel(zh, s)));
    if (badge) {
      meta.append(el('span', `rs-trace-tag is-${badge.chip}`, badge.text));
    }
    btn.append(title, meta);
    btn.addEventListener('click', () => {
      seek(i, 1);
      els.traceList.querySelector('[aria-current="step"]')?.focus({ preventScroll: true });
    });
    entry.append(btn);
    li.append(dot, entry);
    return li;
  });
  els.traceList.replaceChildren(...rows);
  if (focusedStep != null) {
    els.traceList.querySelector(`[data-rs-step="${focusedStep}"]`)?.focus({ preventScroll: true });
  }
}

function paint(s, title) {
  const canvas = el('canvas', 'qc-image');
  canvas.width = canvas.height = 8;
  canvas.setAttribute('role','img');
  canvas.setAttribute('aria-label', title);
  const ctx = canvas.getContext('2d');
  const pixels = ctx.createImageData(8, 8);
  for (const [y, row] of s.rows.entries()) {
    for (let x = 0; x < 8; x++) {
      const p = (y*8 + x)*4;
      for (let c = 0; c < 3; c++) pixels.data[p+c] = parseInt(row.slice(x*6 + c*2, x*6 + c*2 + 2), 16);
      pixels.data[p+3] = 255;
    }
  }
  ctx.putImageData(pixels,0,0);
  return canvas;
}

function resultGrid(zh, run, step, history, seek) {
  const ref = run.references[step.lot];
  const grid = el('div','qc-grid');
  const reads = history.filter(s => s.action === 'read');
  const isReading = step.action === 'read';
  for (const well of fields) {
    const shots = history.filter(s => s.well === well);
    const shot = shots.at(-1);
    const current = step.well === well;
    const tile = el('button', 'qc-field');
    tile.type = 'button';
    tile.disabled = !shot;
    if (current) tile.setAttribute('aria-current','true');
    if (shot) tile.addEventListener('click', () => seek(shot.index));
    const detail = el('span', 'qc-swatches');
    for (const s of shots) detail.append(paint(s, `${step.lot} ${well} · ΔB ${s.gap_dn} DN`));
    if (!shot) detail.append(el('span','qc-empty'));
    const mark = el('strong','',well);
    tile.append(mark,detail);
    if (isReading) {
      tile.append(el('span','qc-target',`${ref[well].toFixed(2)}`));
      for (const r of reads) {
        const off = Math.abs(r.od[well]-ref[well]) > run.limits.max_od_error + 1e-9;
        tile.append(el('span',off ? 'is-off' : 'qc-value',r.od[well].toFixed(4)));
      }
    } else if (shot) {
      for (const s of shots) {
        tile.append(el('span',s.gap_dn > run.limits.max_blue_gap_dn ? 'is-off' : 'qc-value', s.gap_dn.toFixed(2)));
      }
    } else {
      tile.append(el('span','qc-target',zh ? '待拍' : 'Pending'));
    }
    grid.append(tile);
  }
  const note = isReading
    ? (zh ? '目标 OD / 读板 OD' : 'Target OD / observed OD') + (reads.length > 1 ? (zh ? ' / 复测' : ' / retest') : '')
    : (zh ? '左右半幅蓝通道均值差 ΔB，单位 DN' : 'Mean blue difference between left and right halves (DN)');
  const cap = el('div','qc-chart-key');
  cap.append(el('span','',note), el('span','',isReading
    ? (zh ? `允许偏差 ±${run.limits.max_od_error} OD` : `Tolerance ±${run.limits.max_od_error} OD`)
    : (zh ? `上限 ${run.limits.max_blue_gap_dn} DN` : `Limit ${run.limits.max_blue_gap_dn} DN`)));
  const group = el('div','qc-group');
  group.append(cap,grid);
  return group;
}

function largestError(od, ref) {
  const error = well => Math.abs(od[well] - ref[well]);
  const well = fields.reduce((a, b) => error(a) >= error(b) ? a : b);
  return { well, gap: error(well) };
}

function describe(zh, run, step, history, finished) {
  const cmd = run.decisions[step.turn], ref = run.references[step.lot];
  const next = run.decisions[step.turn + 1];
  const trailingHandling = Boolean(next) && next.before_step > step.index + 1 &&
    run.steps.slice(step.index + 1, next.before_step).every(s => s.turn === step.turn && s.kind === 'handling');
  const chartDone = finished && next && (next.before_step === step.index + 1 || trailingHandling);
  const images = history.filter(s => s.action === 'image');
  const previous = images.find(s => s.well === step.well && s !== step);
  const worst = images.slice(0, fields.length).sort((a,b) => b.gap_dn-a.gap_dn)[0];
  const reading = s => {
    const { well: bad, gap } = largestError(s.od, ref);
    return zh ? `${bad} 偏差最大，目标 ${ref[bad].toFixed(2)}，读数 ${s.od[bad].toFixed(4)}，相差 ${gap.toFixed(4)} OD。`
      : `${bad} differs most. Target ${ref[bad].toFixed(2)}, observed ${s.od[bad].toFixed(4)}, gap ${gap.toFixed(4)} OD.`;
  };
  let summary, cue;
  if (step.action === 'balance') {
    summary = finished ? (zh ? '相机已完成白平衡校准。' : 'White balance confirmed.')
      : (zh ? '相机先校准白色基准，避免色偏影响比较。' : 'Set the camera’s white reference before comparing colours.');
    cue = zh ? '检查 8 块仿真色板。先看每个色块是否均匀，再核对吸光度。' :
      'Inspect eight simulated dye plates. Check uniformity first, then compare absorbance against each reference.';
  } else if (step.action === 'image') {
    summary = !finished
      ? (zh ? '正在曝光。相机完成本孔作业后才返回像素。' : 'Exposing this field. Pixels arrive when the camera finishes.')
      : previous ? (zh ? `${step.well} 混匀前后色差从 ${previous.gap_dn} 变为 ${step.gap_dn} DN。`
        : `${step.well} gap changed from ${previous.gap_dn} to ${step.gap_dn} DN after mixing.`)
      : (zh ? `左侧 ${step.left_dn}，右侧 ${step.right_dn}，相差 ${step.gap_dn} DN。`
        : `Left ${step.left_dn}, right ${step.right_dn}. The gap is ${step.gap_dn} DN.`);
    cue = zh ? '一条扫描指令依次拍摄 8 个孔。每个孔都有独立曝光和回执。'
      : 'One scan request runs eight camera jobs, each with its own exposure and receipt.';
    if (previous) cue = zh ? '对同一块板逐孔复拍，与首次图像并排比较。' : 'Compare each new image with the first exposure of this plate.';
    if (chartDone) {
      const top = images.slice(-8).sort((a,b) => b.gap_dn-a.gap_dn)[0];
      cue = zh ? `本轮最大色差为 ${top.well} 的 ${top.gap_dn} DN。${next.action === 'MIX' ? '超过上限，转去混匀。' : '进入读板核对。'}`
        : `Peak gap ${top.gap_dn} DN at ${top.well}. ${next.action === 'MIX' ? 'Above limit. Mix next.' : 'Check absorbance next.'}`;
    }
  } else if (step.action === 'read') {
    summary = finished ? reading(step) : (zh ? '同时采集 8 个孔的读数，等待读板仪回执。' : 'Waiting for the reader to return all eight values.');
    cue = cmd.action === 'RECHECK' ? (zh ? '首次读数超出容差，原板留在此工区独立复核。' : 'The first reading was out of range. Recheck this plate in the same zone.')
      : (zh ? '比较每个孔的读数与这块板的目标值。' : 'Compare each reading with its per-plate target.');
    if (chartDone && next.action === 'RECHECK') cue = zh ? '偏差超过容差，Agent 要求再次读板。' : 'Outside tolerance. Agent requested a repeat reading.';
    if (chartDone && closed(next)) cue = next.action === 'HOLD'
      ? (zh ? '复测仍超出容差。Agent 将这块板留检。' : 'The repeat was also outside tolerance. Agent held this plate for review.')
      : (zh ? '色差和吸光度偏差均在容差内。Agent 接受这块板。' : 'Both checks are within tolerance. Agent accepted this plate.');
  } else if (step.kind === 'handling' || step.action === 'arm_transfer') {
    const src = endpointLabel(zh, step.source);
    const dst = endpointLabel(zh, step.target);
    summary = finished
      ? (zh ? `PF400 已完成从 ${src} 到 ${dst} 的导轨搬运与抓放。` : `PF400 completed transfer from ${src} to ${dst}.`)
      : (zh ? `工位舱门开启，PF400 正沿导轨从 ${src} 抓放至 ${dst}。` : `Station access open. PF400 transferring plate from ${src} to ${dst}.`);
    cue = step.direction === 'load'
      ? (zh ? '先开舱门或伸出托盘，PF400 再放板并安全闭合。' : 'Access opens before placement and closes before the run starts.')
      : (zh ? '作业完成后打开舱门，PF400 取板转至泊位或板架。' : 'After processing, access opens so the arm can retrieve the plate.');
  } else {
    const returning = step.maglev_handoff?.dst_island === 'D1';
    summary = step.action === 'mix'
      ? (zh ? (finished ? '振荡结束，等待同板复拍。' : '振荡器正在处理同一块色板。') :
        (finished ? 'Mixing complete. Re-image this plate next.' : 'The shaker is mixing this plate.'))
      : (zh ? (finished ? '已收到到站回执。' : '跨区转运中，尚未确认到站。') :
        (finished ? 'Arrival confirmed.' : 'In transit. Arrival is not yet confirmed.'));
    cue = returning ? (zh ? '回到成像工区，用同一台相机核对变化。' : 'Return to the same camera to check the effect.')
      : (zh ? `${worst.well} 左右相差 ${worst.gap_dn} DN，超过 ${run.limits.max_blue_gap_dn} DN。Agent 选择混匀。`
        : `${worst.well} gap of ${worst.gap_dn} DN exceeds ${run.limits.max_blue_gap_dn} DN. Agent chose to mix.`);
  }
  return {summary, cue};
}

function liveCarrierMounts(run, step, phase, zh) {
  const done = phase >= 1;
  const base = done
    ? (step.carrier_mounts_end || run.initial_carrier_mounts || {})
    : (step.index > 0 ? (run.steps[step.index - 1]?.carrier_mounts_end || run.initial_carrier_mounts || {}) : (run.initial_carrier_mounts || {}));
  const result = {};
  for (const lot of lots) {
    let text = mountLabel(zh, base[lot]);
    let mode = 'idle';
    if (!done && step.carrier_id === lot) {
      if (step.kind === 'transport' && step.maglev_handoff) {
        const { src_island, dst_island } = step.maglev_handoff;
        text = zh ? `磁浮转运 ${src_island}→${dst_island}` : `Maglev ${src_island}→${dst_island}`;
        mode = 'maglev';
      } else if (step.kind === 'handling') {
        const src = endpointLabel(zh, step.source);
        const dst = endpointLabel(zh, step.target);
        text = `${step.island || 'D1'} PF400 (${src}→${dst})`;
        mode = 'transit';
      }
    }
    result[lot] = { text, mode };
  }
  return result;
}

function buildPlateItinerary(run, lot, zh) {
  const lotSteps = run.steps.filter(s => s.lot === lot);
  if (!lotSteps.length) return [];
  const nodes = [];
  const firstIdx = lotSteps[0].index;
  nodes.push({
    kind: 'origin',
    startIdx: firstIdx,
    endIdx: firstIdx,
    phase: 0,
    title: zh ? `D1 板架 (${lot})` : `D1 Rack (${lot})`,
    meta: `${lotSteps[0].t_start_s.toFixed(1)} s`,
  });
  let i = 0;
  while (i < lotSteps.length) {
    const s = lotSteps[i];
    if (s.action === 'image') {
      let j = i;
      while (j + 1 < lotSteps.length && lotSteps[j + 1].action === 'image' && lotSteps[j + 1].turn === s.turn) j++;
      const last = lotSteps[j];
      const count = j - i + 1;
      nodes.push({
        kind: 'operation',
        startIdx: s.index,
        endIdx: last.index,
        phase: 1,
        title: zh ? `D1-06 成像仪 (${count} 孔)` : `RGB imager (${count} fields)`,
        meta: `#${s.index + 1}..${last.index + 1} · ${s.t_start_s.toFixed(1)}..${last.t_end_s.toFixed(1)} s`,
      });
      i = j + 1;
      continue;
    }
    if (s.action === 'balance') {
      nodes.push({
        kind: 'operation',
        startIdx: s.index,
        endIdx: s.index,
        phase: 1,
        title: zh ? 'D1-06 白平衡校准' : 'D1-06 White balance',
        meta: `#${s.index + 1} · ${s.t_start_s.toFixed(1)}..${s.t_end_s.toFixed(1)} s`,
      });
    } else if (s.kind === 'handling') {
      const src = endpointLabel(zh, s.source);
      const dst = endpointLabel(zh, s.target);
      nodes.push({
        kind: 'handling',
        startIdx: s.index,
        endIdx: s.index,
        phase: 0.5,
        title: `${s.island || 'D1'} PF400 · ${src} → ${dst}`,
        meta: `#${s.index + 1} · ${s.t_start_s.toFixed(1)}..${s.t_end_s.toFixed(1)} s`,
      });
    } else if (s.kind === 'transport' && s.maglev_handoff) {
      const h = s.maglev_handoff;
      nodes.push({
        kind: 'transport',
        startIdx: s.index,
        endIdx: s.index,
        phase: 0.5,
        title: zh ? `磁浮 ${h.src_island} → ${h.dst_island}` : `Maglev ${h.src_island} → ${h.dst_island}`,
        meta: `#${s.index + 1} · ${h.duration_s.toFixed(1)} s`,
      });
    } else if (s.action === 'mix') {
      nodes.push({
        kind: 'operation',
        startIdx: s.index,
        endIdx: s.index,
        phase: 0.5,
        title: zh ? 'B1-07 振荡器混匀' : 'B1-07 Plate shaker',
        meta: `#${s.index + 1} · ${s.t_start_s.toFixed(1)}..${s.t_end_s.toFixed(1)} s`,
      });
    } else if (s.action === 'read') {
      nodes.push({
        kind: 'operation',
        startIdx: s.index,
        endIdx: s.index,
        phase: 0.5,
        title: zh ? 'D1-01 吸光度读板仪' : 'D1-01 Absorbance reader',
        meta: `#${s.index + 1} · ${s.t_start_s.toFixed(1)}..${s.t_end_s.toFixed(1)} s`,
      });
    }
    i++;
  }
  const finalStep = lotSteps.at(-1);
  if (finalStep?.carrier_mounts_end?.[lot]?.startsWith('rack:')) {
    nodes.push({
      kind: 'return',
      startIdx: finalStep.index,
      endIdx: finalStep.index,
      phase: 1,
      title: zh ? `回 D1 板架 (${lot})` : `Return D1 Rack (${lot})`,
      meta: `${finalStep.t_end_s.toFixed(1)} s`,
    });
  }
  return nodes;
}

export function renderOpticsPlateRoute(container, run, step, phase, zh, seek) {
  if (!container || !run || !step) return;
  const done = phase >= 1;
  const tNow = done ? step.t_end_s : Math.min(step.t_end_s, Math.max(step.t_start_s, step.t_start_s + (step.t_end_s - step.t_start_s) * phase));
  const mounts = liveCarrierMounts(run, step, phase, zh);

  const root = el('div', 'qc-route-panel');

  const mountSec = el('div', 'qc-route-section');
  const mountHead = el('div', 'qc-route-heading');
  mountHead.append(
    el('strong', '', zh ? '8 块色板当前物理挂位' : 'Live physical mounts (P1..P8)'),
    el('span', 'qc-route-clock', `t = ${tNow.toFixed(1)} s`),
  );
  const mountGrid = el('div', 'qc-route-mounts');
  for (const lot of lots) {
    const info = mounts[lot];
    const card = el('button', 'qc-route-mount');
    card.type = 'button';
    card.dataset.plate = lot;
    if (lot === step.lot) {
      card.classList.add('is-active');
      card.setAttribute('aria-current', 'true');
    }
    if (info.mode === 'transit') card.classList.add('is-transit');
    if (info.mode === 'maglev') card.classList.add('is-maglev');
    card.append(el('strong', '', lot), el('span', '', info.text));
    const lotStart = run.steps.findIndex(s => s.lot === lot);
    card.addEventListener('click', () => {
      if (lotStart >= 0) seek(lotStart, 0);
    });
    mountGrid.append(card);
  }
  mountSec.append(mountHead, mountGrid);

  const chainSec = el('div', 'qc-route-section');
  const chainHead = el('div', 'qc-route-heading');
  chainHead.append(
    el('strong', '', zh ? `${step.lot} 物理流转路径` : `${step.lot} physical route chain`),
    el('span', '', zh ? '点击节点直达对应步骤，不含未来观测结果' : 'Select any node to jump; future assay outcomes stay hidden'),
  );
  const chain = el('div', 'qc-route-chain');
  const nodes = buildPlateItinerary(run, step.lot, zh);
  nodes.forEach((node, idx) => {
    if (idx > 0) {
      const arrow = el('span', 'qc-route-arrow', '→');
      arrow.setAttribute('aria-hidden', 'true');
      chain.append(arrow);
    }
    const btn = el('button', 'qc-route-node');
    btn.type = 'button';
    btn.dataset.rsStep = String(node.startIdx);
    btn.dataset.nodeKind = node.kind;
    const isCurrent = node.kind === 'origin'
      ? (step.index === node.startIdx && phase < 1)
      : node.kind === 'return'
        ? (step.index === node.endIdx && done)
        : (step.index >= node.startIdx && step.index <= node.endIdx);
    const isFuture = node.kind === 'origin'
      ? (step.index < node.startIdx)
      : node.kind === 'return'
        ? (step.index < node.endIdx || !done)
        : (node.startIdx > step.index);
    if (node.kind === 'handling') btn.classList.add('is-arm');
    if (node.kind === 'transport') btn.classList.add('is-maglev');
    if (isCurrent) {
      btn.classList.add('is-current');
      btn.setAttribute('aria-current', 'step');
    } else if (isFuture) {
      btn.classList.add('is-future');
    } else {
      btn.classList.add('is-done');
    }
    btn.append(el('span', 'qc-route-node-head', node.title), el('span', 'qc-route-node-meta', node.meta));
    btn.addEventListener('click', () => seek(node.startIdx, node.phase));
    chain.append(btn);
  });
  chainSec.append(chainHead, chain);

  root.append(mountSec, chainSec);
  container.replaceChildren(root);
}

function opticsResourceKey(s) {
  if (s.asset === 'rgb_imager') return 'D1_rgb';
  if (s.asset === 'absorbance_reader') return 'D1_reader';
  if (s.kind === 'handling' && s.island === 'D1') return 'D1_arm';
  if (s.kind === 'transport') return 'spine_maglev';
  if (s.kind === 'handling' && s.island === 'B1') return 'B1_arm';
  if (s.asset === 'plate_shaker') return 'B1_shaker';
  return 'D1_arm';
}

export function renderOpticsOccupancy(container, run, step, phase, zh, seek, packTargets) {
  if (!container || !run || !step) return;
  const totalT = Math.max(1, Number(run.duration_s || run.steps.at(-1)?.t_end_s || 1));
  const tNow = phase >= 1 ? step.t_end_s : step.t_start_s + (step.t_end_s - step.t_start_s) * phase;
  const playheadPct = Math.max(0, Math.min(100, (tNow / totalT) * 100));

  const resources = [
    { key: 'D1_rgb', label: zh ? '[D1] RGB 成像仪' : '[D1] RGB imager' },
    { key: 'D1_reader', label: zh ? '[D1] 吸光度读板仪' : '[D1] Absorbance reader' },
    { key: 'D1_arm', label: zh ? '[D1] PF400 导轨臂' : '[D1] PF400 rail arm' },
    { key: 'spine_maglev', label: zh ? '[主干] 磁浮 D1↔B1' : '[Spine] Maglev D1↔B1' },
    { key: 'B1_arm', label: zh ? '[B1] PF400 导轨臂' : '[B1] PF400 rail arm' },
    { key: 'B1_shaker', label: zh ? '[B1] 微孔板振荡器' : '[B1] Plate shaker' },
  ];
  const byRes = new Map(resources.map(r => [r.key, []]));
  for (const s of run.steps) byRes.get(opticsResourceKey(s))?.push(s);

  const hint = el('p', 'rs-occ-hint', zh
    ? '179 步 6 资源时间轴（点击任意色条直达对应步骤，未来区间不泄露读数结论）。'
    : '179 steps across 6 resources. Select any bar to jump; future intervals hide assay results.');

  const gantt = el('div', 'rs-gantt');
  for (const res of resources) {
    const row = el('div', 'rs-gantt-row');
    row.dataset.resource = res.key;
    row.append(el('span', 'rs-gantt-label', res.label));
    const track = el('div', 'rs-gantt-track rs-event-track');
    for (const s of byRes.get(res.key) || []) {
      const isFuture = s.index > step.index;
      const isCurrent = s.index === step.index;
      const kindCls = s.kind === 'handling' ? 'is-arm' : s.kind === 'transport' ? 'is-maglev' : 'is-op';
      const cls = ['rs-gantt-bar', isFuture ? 'is-future' : kindCls, isCurrent ? 'is-current' : ''].filter(Boolean).join(' ');
      const tip = `#${s.index + 1} · ${res.label} (${s.lot}) · ${s.t_start_s.toFixed(1)} to ${s.t_end_s.toFixed(1)} s`;
      const btn = el('button', cls);
      btn.type = 'button';
      btn.dataset.from = String(s.t_start_s / totalT);
      btn.dataset.until = String(s.t_end_s / totalT);
      btn.dataset.rsStep = String(s.index);
      btn.setAttribute('aria-current', isCurrent ? 'step' : 'false');
      btn.title = tip;
      btn.setAttribute('aria-label', tip);
      btn.append(el('span', ''));
      btn.addEventListener('click', () => seek(s.index, s.kind === 'operation' ? 1 : 0.5));
      track.append(btn);
    }
    const playhead = el('span', 'rs-gantt-playhead');
    playhead.style.left = `${playheadPct.toFixed(2)}%`;
    playhead.setAttribute('aria-hidden', 'true');
    track.append(playhead);
    row.append(track);
    gantt.append(row);
  }

  const axis = el('div', 'rs-gantt-axis');
  const spacer = el('span', 'rs-gantt-label');
  spacer.setAttribute('aria-hidden', 'true');
  const ticks = el('div', 'rs-gantt-ticks');
  for (const frac of [0, 0.25, 0.5, 0.75, 1]) {
    ticks.append(el('span', '', `${(totalT * frac).toFixed(0)} s`));
  }
  axis.append(spacer, ticks);
  gantt.append(axis);

  const maglevSteps = run.steps.filter(s => s.kind === 'transport' && s.maglev_handoff);
  const tableWrap = el('div', 'rs-l5-handoff-wrap');
  const table = el('table', 'rs-l5-table');
  const thead = document.createElement('thead');
  const headTr = document.createElement('tr');
  for (const col of [
    zh ? '步骤' : 'Step',
    zh ? '色板' : 'Plate',
    zh ? '跨区路径' : 'Route',
    zh ? '时间窗' : 'Window',
    zh ? '磁浮行程' : 'Maglev leg',
  ]) {
    const th = document.createElement('th');
    th.textContent = col;
    headTr.append(th);
  }
  thead.append(headTr);
  const tbody = document.createElement('tbody');
  for (const s of maglevSteps) {
    const h = s.maglev_handoff;
    const tr = document.createElement('tr');
    if (s.index === step.index) tr.className = 'is-current-row';
    else if (s.index > step.index) tr.className = 'is-future';

    const tdStep = document.createElement('td');
    const jumpBtn = el('button', 'rs-chip-btn', `#${s.index + 1}`);
    jumpBtn.type = 'button';
    jumpBtn.dataset.rsMaglevStep = String(s.index);
    jumpBtn.addEventListener('click', () => seek(s.index, 0.5));
    tdStep.append(jumpBtn);

    const tdPlate = document.createElement('td');
    tdPlate.append(el('code', '', s.lot));

    const tdRoute = document.createElement('td');
    tdRoute.textContent = `${h.src_island} -> ${h.dst_island}`;

    const tdWin = document.createElement('td');
    tdWin.textContent = `${s.t_start_s.toFixed(1)} to ${s.t_end_s.toFixed(1)} s`;

    const tdLeg = document.createElement('td');
    const nTiles = Array.isArray(h.tiles) ? h.tiles.length : 14;
    tdLeg.textContent = zh ? `${h.duration_s.toFixed(1)} s · ${nTiles} 格` : `${h.duration_s.toFixed(1)} s · ${nTiles} tiles`;

    tr.append(tdStep, tdPlate, tdRoute, tdWin, tdLeg);
    tbody.append(tr);
  }
  table.append(thead, tbody);
  tableWrap.append(table);

  container.replaceChildren(hint, gantt, tableWrap);
  packTargets?.(container);
}

export function renderOptics(els, run, step, zh, seek, options = {}) {
  const activeDataView = options.activeDataView || 'readings';
  const packTargets = options.packOccupancyTargets;
  const traceFilter = options.traceFilter || 'all';
  const start = step.t_start_s, end = step.t_end_s;
  const { operation, handling = 0, transport } = run.counts;
  const dev = {
    rgb_imager: zh ? 'RGB 成像仪' : 'RGB imager',
    plate_shaker: zh ? '微孔板振荡器' : 'Plate shaker',
    absorbance_reader: zh ? '吸光度读板仪' : 'Absorbance reader',
    planar_motor_platform: zh ? '磁悬浮转运' : 'Maglev transfer',
    pf400_z750: zh ? 'PF400 导轨机械臂' : 'PF400 rail arm',
  }[step.asset] || step.asset;
  els.budgetSummary.textContent = zh
    ? `${operation} 次作业 · ${handling} 次岛内转运 · ${transport} 次跨区转运 · ${run.decisions.length} 个决策点`
    : `${operation} instrument jobs · ${handling} local handoffs · ${transport} transfers · ${run.decisions.length} decisions`;
  els.sourceBadge.textContent = zh ? 'LabDojo CLI 实录' : 'Recorded CLI Run';
  els.sideStep.textContent = els.stepCounter.textContent;
  els.sideRole.dataset.role = step.kind === 'transport' ? 'transport' : step.kind === 'handling' ? 'arm' : 'instrument';
  els.sideRole.textContent = step.kind === 'transport'
    ? (zh ? '跨区转运' : 'Transfer')
    : step.kind === 'handling'
      ? (zh ? '导轨机械臂' : 'Rail arm')
      : (zh ? '仪器作业' : 'Instrument job');
  els.sidePlate.hidden = !step.carrier_id;
  els.sidePlate.textContent = step.carrier_id ?? '';
  if (step.carrier_id) els.sidePlate.dataset.plate = step.carrier_id.toLowerCase();
  else delete els.sidePlate.dataset.plate;
  els.sideDevice.textContent = step.seat ? `${step.seat} · ${dev}` : dev;
  els.sideTime.textContent = `${start.toFixed(1)} → ${end.toFixed(1)} s`;
  els.sideTimeLapse.hidden = true;
  els.sideTitle.textContent = step.action === 'read' && run.decisions[step.turn].action === 'RECHECK'
    ? (zh ? '复测吸光度' : 'Recheck absorbance')
    : choose(zh, step);
  els.sideCallout.hidden = false;
  els.sideCallout.dataset.kind = 'decision';
  els.sideCalloutLabel.textContent = zh ? '决策点' : 'Decision';
  els.dataHeading.textContent = activeDataView === 'plate'
    ? (zh ? `${step.lot} 色板 · 色板轨迹` : `${step.lot} · Plate route`)
    : activeDataView === 'occupancy'
      ? (zh ? 'Foundry One · 设备占用与磁浮路由' : 'Foundry One · Device occupancy & maglev routes')
      : (zh ? `${step.lot} 色板 · 仪器读数` : `${step.lot} · Instrument readings`);
  renderPlateControls(els, run, step, zh, seek);
  const panel = els.dispatchPanel;
  const meter = el('progress','qc-progress');
  meter.setAttribute('aria-label',zh ? '当前作业进度' : 'Current progress');
  meter.max = 1;
  const history = run.steps.slice(0,step.index).filter(s => s.lot === step.lot);
  const chart = el('div','qc-chart');
  const details = el('details','qc-receipt');
  const header = el('summary','');
  const raw = el('pre','');
  details.append(header,raw);
  const strip = el('div', 'qc-outcomes');
  panel.replaceChildren(chart, meter, strip, details);
  const totalT = Math.max(1, Number(run.duration_s || run.steps.at(-1)?.t_end_s || 1));
  let occupancyBuilt = false;
  let previous;
  return phase => {
    const done = phase >= 1;
    const last = done && step.index === run.steps.length-1;
    const rawT = done ? end : Math.min(end, Math.max(start, start + (end - start) * phase));
    const scrubT = Number(rawT.toFixed(6));
    const label = (zh ? '仿真时间' : 'Sim time') + ' · ' + rawT.toFixed(1) + ' s';
    if (els.clock.textContent !== label || els.scrubber.getAttribute('aria-valuetext') !== label) {
      els.clock.textContent = label;
      els.scrubber.setAttribute('aria-valuetext',label);
    }
    if (Math.abs(els.scrubber.valueAsNumber - scrubT) > 1e-6) els.scrubber.valueAsNumber = scrubT;
    els.btnStart.disabled = els.btnPrev.disabled = rawT <= 1e-6;
    els.btnNext.disabled = last;
    meter.value = phase;
    if (activeDataView === 'occupancy' && els.panelOccupancy) {
      if (!occupancyBuilt) {
        renderOpticsOccupancy(els.panelOccupancy, run, step, phase, zh, seek, packTargets);
        occupancyBuilt = true;
      } else {
        const pct = Math.max(0, Math.min(100, (rawT / totalT) * 100));
        els.panelOccupancy.querySelectorAll('.rs-gantt-playhead').forEach(node => {
          node.style.left = `${pct.toFixed(2)}%`;
        });
      }
    }
    if (activeDataView === 'plate' && els.panelPlate) {
      const routeClock = els.panelPlate.querySelector('.qc-route-clock');
      if (routeClock) routeClock.textContent = `t = ${rawT.toFixed(1)} s`;
    }
    if (done === previous) return;
    previous = done;
    if (activeDataView === 'plate' && els.panelPlate) {
      renderOpticsPlateRoute(els.panelPlate, run, step, phase, zh, seek);
    }
    els.verdictPill.hidden = !last;
    if (last) {
      delete els.verdictPill.dataset.verdict;
      els.verdictPill.textContent = zh ? '质检完成' : 'Inspection complete';
    }
    renderOpticsTraceList(els, run, step, done, zh, seek, traceFilter);
    const visible = done ? history.concat(step) : history;
    const {summary, cue} = describe(zh,run,step,visible,done);
    els.sideSummary.textContent = summary;
    els.sideCalloutText.textContent = cue;
    chart.replaceChildren(resultGrid(zh,run,step,visible,seek));
    const finished = run.decisions.filter(d => closed(d) && d.before_step <= step.index + Number(done));
    strip.replaceChildren(...finished.map(d => {
      const hold = d.action === 'HOLD';
      const b = el('button', hold ? 'is-held' : '', d.plate + ' ' + (hold ? (zh ? '留检' : 'Hold') : (zh ? '通过' : 'OK')));
      b.type = 'button';
      const holdStep = run.steps[d.before_step]?.turn === run.decisions.indexOf(d) ? d.before_step : d.before_step - 1;
      b.addEventListener('click', () => seek(holdStep));
      return b;
    }));
    header.textContent = (zh ? '查看回执' : 'View receipt') + ' · ' + step.job_id;
    details.hidden = !done;
    if (!done) details.open = false;
    raw.textContent = done ? JSON.stringify(step,null,2) : '';
  };
}
