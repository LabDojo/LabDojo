// Display recorded official labdojo CLI commands directly without synthetic wrappers.
export function primaryCliCommand(commands) {
  if (!Array.isArray(commands) || !commands.length) return '';
  const submit = commands.find(cmd => typeof cmd === 'string' && cmd.startsWith('labdojo submit'));
  if (submit) return submit;
  return String(commands[0]);
}

function node(tag, cls, text) {
  const n = document.createElement(tag);
  n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

export function copyTextButton(text, zh) {
  const copy = node('button', 'rs-cmd-copy', zh ? '复制' : 'Copy');
  copy.type = 'button';
  copy.dataset.rsCopyCmd = '';
  copy.addEventListener('click', async () => {
    try {
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text);
      else {
        const area = document.createElement('textarea');
        area.value = text;
        area.readOnly = true;
        area.style.position = 'fixed';
        document.body.append(area);
        try {
          area.select();
          if (!document.execCommand('copy')) throw new Error('Copy unavailable');
        } finally {
          area.remove();
          copy.focus({ preventScroll: true });
        }
      }
      copy.textContent = zh ? '已复制' : 'Copied';
    } catch {
      copy.textContent = zh ? '请手动复制' : 'Select to copy';
    }
    setTimeout(() => { copy.textContent = zh ? '复制' : 'Copy'; }, 1500);
  });
  return copy;
}

export function commandBox(lines, label, zh) {
  const box = node('div', 'rs-cmd-box');
  const head = node('div', 'rs-cmd-head');
  const copy = copyTextButton(lines.join('\n'), zh);
  head.append(node('span', 'rs-cmd-label', label), copy);
  const pre = node('pre', 'rs-cmd-pre');
  pre.append(node('code', '', lines.map(line => '$ ' + line).join('\n')));
  box.append(head, pre);
  return box;
}

// A disposition is issued at the last reading's boundary. A scan on
// the next plate may share the same time, but belongs to the next step.
export function dispositionAfter(run, step) {
  const next = run.decisions?.[step.turn + 1];
  if (next?.before_step !== step.index + 1 || !['HOLD', 'ACCEPT'].includes(next.action)) return null;
  if (run.steps?.[next.before_step]?.turn === step.turn + 1) return null;
  return next;
}

export function mountTimedCommand(els, run, step, zh) {
  const group = node('div', 'rs-timed-call');
  const decision = run.decisions?.[step.turn];
  const stepLines = Array.isArray(step.cli_commands) && step.cli_commands.length
    ? step.cli_commands.map(String)
    : (Array.isArray(decision?.cli_commands) ? decision.cli_commands.map(String) : []);
  const turn = decision ? step.turn : step.index;
  const index = turn + 1;
  const total = decision ? run.decisions.length : run.steps.length;
  const label = zh ? 'Agent 实际调用' : (stepLines.length === 1 ? 'Recorded agent command' : 'Recorded agent commands');
  const groupLabel = decision ? (zh ? '决策 ' : 'Decision ') : '';
  const box = commandBox(stepLines, `${label} · ${groupLabel}${index}/${total}`, zh);
  const caption = node('p', 'rs-call-context');
  // A decision can span several steps. Only the current step's commands are shown.
  const at = (step.t_start_s ?? step.receipt?.start_s ?? decision?.at_s ?? 0).toFixed(1);
  const count = stepLines.length;
  caption.textContent = zh
    ? `本步开始于 ${at} s · ${count} 条 CLI 命令`
    : `Step starts at ${at} s · ${count} CLI ${count === 1 ? 'command' : 'commands'}`;
  const result = node('div', 'rs-command-result');
  group.append(box, caption, result);
  els.currentCommand.replaceChildren(group);

  // Time scrub within a job does not rebuild the whole trace. Explicitly
  // clear any late receipt, including zero-duration accept/hold decisions.
  let previous;
  return phase => {
    const done = phase >= 1;
    if (done === previous) return;
    previous = done;
    result.replaceChildren();
    if (!done) {
      result.append(node('span', 'rs-awaiting', zh ? '等待本步回执' : 'Awaiting receipt'));
      return;
    }
    const details = node('details', 'rs-step-cli');
    const receipt = decision ? step : step.receipt;
    const ref = decision ? step.job_id : `${step.carrier_id} → ${step.receipt.confirmed}`;
    details.append(node('summary', '', (zh ? '查看回执 · ' : 'Receipt · ') + ref),
      node('pre', 'rs-cli-pre', JSON.stringify(receipt, null, 2)));
    result.append(details);
    const closing = dispositionAfter(run, step);
    if (closing?.cli_commands?.length) {
      const choice = zh ? '收到读数后，Agent 调用' : 'Agent command after reading';
      result.append(commandBox(closing.cli_commands.map(String),
        `${choice} · ${groupLabel}${index + 1}/${total}`, zh));
    }
  };
}
