"""Scenario Lab admin page."""

from __future__ import annotations


SCENARIO_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mojing Agent Trace Lab</title>
<style>
* { box-sizing: border-box; }
body {
  margin: 0;
  min-height: 100vh;
  background: #101114;
  color: #e6e8ee;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
header {
  height: 54px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 22px;
  background: #191b21;
  border-bottom: 1px solid #2b2f3a;
}
h1 { margin: 0; font-size: 16px; color: #c8b4f8; }
button {
  border: 0;
  border-radius: 6px;
  padding: 8px 12px;
  font-size: 13px;
  cursor: pointer;
  color: #fff;
  background: #2d3442;
}
button.primary { background: #7c3aed; }
button.secondary { background: #2563eb; }
button.ghost { background: #262b35; color: #b9c0d0; }
button.danger { background: #9f1d1d; }
button:disabled { opacity: .45; cursor: not-allowed; }
input, select, textarea {
  width: 100%;
  border: 1px solid #303646;
  border-radius: 6px;
  background: #101218;
  color: #e6e8ee;
  padding: 8px 9px;
  font-size: 13px;
  outline: none;
}
textarea {
  min-height: 64px;
  resize: vertical;
  line-height: 1.55;
}
pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  line-height: 1.55;
  color: #b7c0d4;
}
label { display: block; margin: 0 0 5px; font-size: 12px; color: #7d8598; }
.toolbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.shell { display: grid; grid-template-rows: auto minmax(0, 1fr); height: calc(100vh - 54px); }
.config {
  padding: 14px 18px;
  display: grid;
  grid-template-columns: 180px 260px 150px minmax(260px, 1fr) auto;
  gap: 12px;
  align-items: end;
  border-bottom: 1px solid #2b2f3a;
  background: #14161b;
}
.workspace {
  display: grid;
  grid-template-columns: 430px minmax(0, 1fr);
  min-height: 0;
}
.left, .right { overflow: auto; padding: 16px; }
.left { border-right: 1px solid #2b2f3a; background: #14161b; }
.agent-inputs {
  display: grid;
  grid-template-columns: 1fr;
  gap: 14px;
}
.agent-panel, .section, .turn-card {
  border: 1px solid #2b2f3a;
  background: #181b22;
  border-radius: 8px;
}
.agent-head, .turn-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: #20242d;
  border-bottom: 1px solid #2b2f3a;
}
.agent-title { font-size: 13px; color: #e6e8ee; font-weight: 600; }
.agent-sub { font-size: 11px; color: #8791a5; }
.agent-body { padding: 12px; display: grid; gap: 10px; }
.turn-input {
  border: 1px solid #303646;
  border-radius: 8px;
  padding: 10px;
  background: #11141a;
}
.turn-input-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12px;
  color: #7d8598;
}
.media-input {
  margin-top: 8px;
  font-family: "JetBrains Mono", "Fira Code", monospace;
  font-size: 12px;
}
.section { padding: 14px; margin-bottom: 14px; }
.section h2 { margin: 0 0 10px; font-size: 13px; color: #9da6ba; }
.summary {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 14px;
}
.metric {
  border: 1px solid #2b2f3a;
  background: #181b22;
  border-radius: 8px;
  padding: 11px;
}
.metric .k { font-size: 11px; color: #778196; text-transform: uppercase; }
.metric .v { margin-top: 5px; font-size: 15px; color: #dfe6f3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.window-results {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  align-items: start;
}
.window-card {
  border: 1px solid #2b2f3a;
  background: #171a21;
  border-radius: 8px;
  overflow: hidden;
}
.window-head {
  padding: 10px 12px;
  background: #20242d;
  border-bottom: 1px solid #2b2f3a;
}
.window-head strong { font-size: 13px; }
.window-head span { display: block; margin-top: 4px; color: #7d8598; font-size: 11px; }
.window-body { padding: 12px; display: grid; gap: 12px; }
.turn-card { overflow: hidden; margin: 0; }
.turn-title { font-size: 13px; }
.badge { color: #b9f2c8; }
.badge.fail { color: #ffb4b4; }
.turn-body { padding: 12px; display: grid; gap: 10px; }
.block {
  border: 1px solid #2c3342;
  background: #11141a;
  border-radius: 7px;
  padding: 10px;
}
.block h3 { margin: 0 0 7px; font-size: 12px; color: #8d98ae; }
.text {
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.6;
  font-size: 13px;
}
.kv {
  display: grid;
  grid-template-columns: 104px minmax(0, 1fr);
  gap: 5px 10px;
  font-family: "JetBrains Mono", "Fira Code", monospace;
  font-size: 12px;
}
.kv div:nth-child(odd) { color: #758197; }
.list { display: grid; gap: 6px; font-family: "JetBrains Mono", "Fira Code", monospace; font-size: 12px; }
.item {
  padding: 7px 8px;
  border-radius: 6px;
  background: #0d1016;
  border: 1px solid #252b38;
  white-space: pre-wrap;
  word-break: break-word;
}
.empty { color: #606b7d; font-style: italic; font-size: 12px; }
details {
  border: 1px solid #2c3342;
  border-radius: 7px;
  background: #101319;
  padding: 8px 10px;
}
summary { cursor: pointer; color: #aeb8ca; font-size: 12px; }
details > div { margin-top: 9px; }
.chat-msg {
  padding: 8px;
  border-radius: 7px;
  border: 1px solid #252b38;
  background: #101319;
}
.chat-msg .role { color: #9da6ba; font-size: 11px; margin-bottom: 4px; }
.status { font-size: 12px; color: #8b95a8; }
@media (max-width: 1500px) {
  .workspace { grid-template-columns: 390px minmax(0, 1fr); }
  .window-results { grid-template-columns: 1fr; }
}
</style>
</head>
<body>
<header>
  <h1>Mojing Agent Trace Lab</h1>
  <div class="toolbar">
    <button class="ghost" onclick="loadPreset('main')">主 Agent 示例</button>
    <button class="ghost" onclick="loadPreset('suite')">三窗口示例</button>
    <button class="ghost" onclick="location.href='/admin/editor'">Prompt Admin</button>
  </div>
</header>
<div class="shell">
  <div class="config">
    <div>
      <label>Journey Stage</label>
      <select id="stage">
        <option value="novice">novice</option>
        <option value="explore">explore</option>
      </select>
    </div>
    <div>
      <label>Tenant Key（留空自动生成）</label>
      <input id="tenant" placeholder="test_user_001">
    </div>
    <div>
      <label>后台等待秒数</label>
      <input id="wait" type="number" min="0" max="120" value="3">
    </div>
    <div>
      <label>Seed JSON（可选）</label>
      <input id="seed" spellcheck="false" value="{}">
    </div>
    <div class="toolbar">
      <button id="run" class="primary" onclick="runSuite()">运行</button>
      <button class="secondary" onclick="downloadJson()" id="download" disabled>导出</button>
    </div>
  </div>
  <div class="workspace">
    <div class="left">
      <div class="agent-inputs">
        <div class="agent-panel" data-agent="main">
          <div class="agent-head">
            <div><div class="agent-title">主 Agent</div><div class="agent-sub">main:{tenant}</div></div>
            <button class="ghost" onclick="addTurn('main')">加一轮</button>
          </div>
          <div class="agent-body" id="turns-main"></div>
        </div>
        <div class="agent-panel" data-agent="skin_diary">
          <div class="agent-head">
            <div><div class="agent-title">肌肤日记子 Agent</div><div class="agent-sub">skin_diary:{tenant}</div></div>
            <button class="ghost" onclick="addTurn('skin_diary')">加一轮</button>
          </div>
          <div class="agent-body" id="turns-skin_diary"></div>
        </div>
        <div class="agent-panel" data-agent="deep_report">
          <div class="agent-head">
            <div><div class="agent-title">深度分析报告子 Agent</div><div class="agent-sub">deep_report:{tenant}</div></div>
            <button class="ghost" onclick="addTurn('deep_report')">加一轮</button>
          </div>
          <div class="agent-body" id="turns-deep_report"></div>
        </div>
      </div>
      <div class="toolbar" style="margin-top:14px;">
        <button class="danger" onclick="clearAllTurns()">清空全部</button>
        <span id="status" class="status"></span>
      </div>
    </div>
    <div class="right">
      <div id="results">
        <div class="section">
          <h2>结果</h2>
          <div class="empty">运行后会展示三条会话窗口、每轮 TTFT、完整首轮 prompt、attention packets、工具/gate 返回、runtime task、postprocess/topic 变化和子 Agent 派发消息。</div>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
const AGENTS = ['main', 'skin_diary', 'deep_report'];
const AGENT_LABELS = {
  main: '主 Agent',
  skin_diary: '肌肤日记',
  deep_report: '深度分析报告',
};
let lastReport = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function turnsBox(agent) {
  return document.getElementById(`turns-${agent}`);
}

function addTurn(agent, user = '', media = '') {
  const box = turnsBox(agent);
  const idx = box.children.length + 1;
  if (idx > 30) return alert('每个窗口最多 30 轮');
  const div = document.createElement('div');
  div.className = 'turn-input';
  div.innerHTML = `
    <div class="turn-input-head">
      <span>${esc(AGENT_LABELS[agent])} Turn ${idx}</span>
      <button class="ghost" onclick="this.closest('.turn-input').remove(); renumberTurns('${agent}')">删除</button>
    </div>
    <label>User Query</label>
    <textarea class="turn-user" placeholder="输入用户 query">${esc(user)}</textarea>
    <input class="media-input turn-media" placeholder="图片 URL，可多行或逗号分隔" value="${esc(media)}">
  `;
  box.appendChild(div);
}

function renumberTurns(agent) {
  [...turnsBox(agent).querySelectorAll('.turn-input')].forEach((el, i) => {
    el.querySelector('.turn-input-head span').textContent = `${AGENT_LABELS[agent]} Turn ${i + 1}`;
  });
}

function clearAllTurns() {
  AGENTS.forEach(agent => { turnsBox(agent).innerHTML = ''; });
  addTurn('main');
}

function readSeed() {
  const raw = document.getElementById('seed').value.trim();
  if (!raw) return {};
  return JSON.parse(raw);
}

function readTurns(agent) {
  return [...turnsBox(agent).querySelectorAll('.turn-input')].map(el => {
    const user = el.querySelector('.turn-user').value.trim();
    const mediaRaw = el.querySelector('.turn-media').value.trim();
    const media = mediaRaw
      ? mediaRaw.split(/[\n,]/).map(s => s.trim()).filter(Boolean)
      : [];
    return { user, media };
  }).filter(t => t.user || t.media.length);
}

function loadPreset(name) {
  clearAllTurns();
  document.getElementById('seed').value = '{}';
  document.getElementById('stage').value = 'novice';
  if (name === 'suite') {
    turnsBox('main').innerHTML = '';
    addTurn('main', '你好呀');
    addTurn('main', '我今天脸上好像有点痘痘');
    addTurn('main', '给你一张清晰正脸照，你帮我看看。', 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/test-photos/user290_face_20260406.png');
    addTurn('main', '我最近有点焦虑，能不能让深度分析报告助手也帮我整理一份？');
    addTurn('skin_diary', '你帮我看看今天这份肌肤日记有什么重点？');
    addTurn('deep_report', '你现在这份深度分析报告进展怎么样？');
    return;
  }
  turnsBox('main').innerHTML = '';
  addTurn('main', '你好呀');
  addTurn('main', '我今天脸上好像有点痘痘');
  addTurn('main', '给你一张清晰正脸照，你帮我看看。', 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/test-photos/user290_face_20260406.png');
}

async function runSuite() {
  const btn = document.getElementById('run');
  const status = document.getElementById('status');
  let seed = {};
  try {
    seed = readSeed();
  } catch (err) {
    alert('Seed JSON 不合法：' + err.message);
    return;
  }
  const windows = {};
  let totalTurns = 0;
  AGENTS.forEach(agent => {
    const turns = readTurns(agent);
    totalTurns += turns.length;
    windows[agent] = { turns };
  });
  if (!totalTurns) {
    alert('至少填写一个窗口的一轮 query 或图片 URL');
    return;
  }
  btn.disabled = true;
  status.textContent = '运行中...';
  document.getElementById('results').innerHTML = '<div class="section"><h2>结果</h2><div class="empty">运行中，请等待主/子 Agent 生命周期结束。</div></div>';
  const payload = {
    initial_stage: document.getElementById('stage').value,
    tenant_key: document.getElementById('tenant').value.trim(),
    wait_side_effects_s: Number(document.getElementById('wait').value || 0),
    seed,
    windows,
  };
  try {
    const res = await fetch('/admin/scenario/suite/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    lastReport = data;
    renderSuite(data);
    document.getElementById('download').disabled = false;
    status.textContent = `完成：${data.verdict || 'DONE'}`;
  } catch (err) {
    status.textContent = '运行失败';
    document.getElementById('results').innerHTML = `<div class="section"><h2>错误</h2><pre>${esc(err.message)}</pre></div>`;
  } finally {
    btn.disabled = false;
  }
}

function renderSuite(report) {
  const windows = report.windows || {};
  const html = `
    <div class="summary">
      <div class="metric"><div class="k">Scenario</div><div class="v">${esc(report.scenario)}</div></div>
      <div class="metric"><div class="k">Tenant</div><div class="v">${esc(report.tenant_key)}</div></div>
      <div class="metric"><div class="k">Stage</div><div class="v">${esc(report.initial_stage)}</div></div>
      <div class="metric"><div class="k">Verdict</div><div class="v">${esc(report.verdict)}</div></div>
      <div class="metric"><div class="k">Run Dir</div><div class="v">${esc(report.run_dir)}</div></div>
    </div>
    <div class="window-results">
      ${AGENTS.map(agent => renderWindow(agent, windows[agent] || {}, report.sessions?.[agent] || {})).join('')}
    </div>
  `;
  document.getElementById('results').innerHTML = html;
}

function renderWindow(agent, windowReport, session) {
  const turns = windowReport.turns || [];
  return `
    <div class="window-card">
      <div class="window-head">
        <strong>${esc(AGENT_LABELS[agent])}</strong>
        <span>${esc(windowReport.session_key || '-')} · ${esc(windowReport.verdict || 'SKIPPED')}</span>
      </div>
      <div class="window-body">
        <div class="block">
          <h3>Conversation Window</h3>
          ${renderSessionMessages(session)}
        </div>
        ${turns.length ? turns.map(t => renderTurn(t, agent)).join('') : '<div class="empty">no scripted turn in this window</div>'}
      </div>
    </div>
  `;
}

function renderSessionMessages(session) {
  const messages = session.recent_messages || [];
  if (!messages.length) return '<div class="empty">no persisted message</div>';
  return `<div class="list">${messages.map(m => `
    <div class="chat-msg">
      <div class="role">#${esc(m.seq)} · ${esc(m.role)}${m.tool_name ? ' · ' + esc(m.tool_name) : ''}</div>
      <div class="text">${esc(m.content || '(non-text/tool message)')}</div>
    </div>
  `).join('')}</div>`;
}

function renderTurn(t, agent) {
  const state = t.state_changes || {};
  return `
    <div class="turn-card">
      <div class="turn-title">
        <span>Turn ${esc(t.turn)} · ${esc(t.phase || 'measured')}</span>
        <span class="${t.verdict === 'FAIL' ? 'badge fail' : 'badge'}">${esc(t.verdict || 'DONE')}</span>
      </div>
      <div class="turn-body">
        <div class="block"><h3>User</h3><div class="text">${esc(t.user)}</div></div>
        <div class="block"><h3>Assistant</h3><div class="text">${esc(t.reply_preview || '(empty)')}</div></div>
        <div class="block"><h3>Timing</h3>${renderTiming(t.timing || {}, t.first_token_reply)}</div>
        <div class="block"><h3>Attention Packets</h3>${renderAttention(t.attention || [], t.prompt || [])}</div>
        <div class="block"><h3>Tools / Gate</h3>${renderTools(t.tools || [])}</div>
        <div class="block"><h3>Postprocess / Topic</h3>${renderStateChanges(state, t.runtime_tasks_created || [])}</div>
        <div class="block"><h3>Business Jobs</h3>${renderBusinessJobs(t.business_jobs || {})}</div>
        <div class="block"><h3>Subagent Dispatch Delta</h3>${renderSubagentDelta(state.subagent_session_delta || {})}</div>
        <details ${Number(t.turn) === 1 ? 'open' : ''}>
          <summary>Prompt Capture ${Number(t.turn) === 1 ? '(首轮完整)' : '(后续关键片段)'}</summary>
          <div>${renderPrompt(t.prompt || [])}</div>
        </details>
      </div>
    </div>
  `;
}

function renderTiming(timing, firstTokenReply) {
  return `<div class="kv">
    <div>TTFT</div><div>${fmtMs(timing.ttft_ms)}</div>
    <div>Total</div><div>${fmtMs(timing.total_ms)}</div>
    <div>First Token</div><div>${esc(timing.first_token_status || '-')}</div>
    <div>Opener</div><div>${esc(firstTokenReply || '-')}</div>
  </div>`;
}

function renderAttention(attention, promptCaptures) {
  const actual = [];
  attention.forEach(c => (c.packets || []).forEach(p => actual.push(p)));
  if (!actual.length) {
    const inferred = [];
    promptCaptures.forEach(c => (c.attention_packets || []).forEach(p => {
      if (p.emitted) inferred.push(p);
    }));
    if (!inferred.length) return '<div class="empty">no attention packet emitted</div>';
    return `<div class="list">${inferred.map(p => renderAttentionItem(p, true)).join('')}</div>`;
  }
  return `<div class="list">${actual.map(p => renderAttentionItem(p, false)).join('')}</div>`;
}

function renderAttentionItem(p, inferred) {
  return `<div class="item">${inferred ? '[inferred] ' : ''}${esc(p.source)} | ${esc(p.placement)} | ${esc(p.lifetime)} | priority=${esc(p.priority ?? '-')}
${esc(p.content_preview || '')}</div>`;
}

function renderTools(tools) {
  if (!tools.length) return '<div class="empty">no tool called</div>';
  return `<div class="list">${tools.map(x => `
    <div class="item">- ${esc(x.tool_name)} | ok=${esc(x.ok)} | action=${esc(x.action || '-')} | status=${esc(x.status || '-')} | ${esc(x.duration_ms)}ms
arguments=${esc(JSON.stringify(x.arguments || {}, null, 2))}
result=${esc(JSON.stringify(x.result || {}, null, 2))}
${x.error ? 'error=' + esc(x.error) : ''}</div>
  `).join('')}</div>`;
}

function renderStateChanges(state, createdTasks) {
  return `
    <div class="list">
      <div class="item">docs_changed=${esc(JSON.stringify(state.docs_changed || [], null, 2))}</div>
      <div class="item">topic_changed=${esc(state.topic_changed)}
topic_reminder_after=${esc(state.topic_reminder_after || '')}
topic_state_after=${esc(JSON.stringify(state.topic_state_after || {}, null, 2))}</div>
      <div class="item">runtime_tasks_created=${esc(JSON.stringify(createdTasks || [], null, 2))}</div>
    </div>
  `;
}

function renderBusinessJobs(jobs) {
  return `<div class="list">
    <div class="item">image_jobs_created=${esc(JSON.stringify(jobs.image_jobs_created || [], null, 2))}</div>
    <div class="item">cron_jobs_created=${esc(JSON.stringify(jobs.cron_jobs_created || [], null, 2))}</div>
    <div class="item">skin_diary_results_created=${esc(JSON.stringify(jobs.skin_diary_results_created || [], null, 2))}</div>
  </div>`;
}

function renderSubagentDelta(delta) {
  const names = Object.keys(delta || {});
  if (!names.length) return '<div class="empty">no subagent snapshot</div>';
  return `<div class="list">${names.map(name => {
    const d = delta[name] || {};
    return `<div class="item">${esc(name)}: +${esc(d.message_count_delta ?? 0)} messages (${esc(d.message_count_before ?? 0)} -> ${esc(d.message_count_after ?? 0)})
new_messages=${esc(JSON.stringify(d.new_messages || [], null, 2))}</div>`;
  }).join('')}</div>`;
}

function renderPrompt(captures) {
  if (!captures.length) return '<div class="empty">no prompt captured</div>';
  return captures.map(c => `
    <details open>
      <summary>LLM Call ${esc(c.call)} · messages=${esc(c.message_count)}</summary>
      <div class="list">${(c.messages || []).map(renderPromptMessage).join('')}</div>
    </details>
  `).join('');
}

function renderPromptMessage(m) {
  const stable = m.stable_prefix_preview ? `\n\n[stable_prefix]\n${m.stable_prefix_preview}` : '';
  const dynamic = m.dynamic_tail_preview ? `\n\n[dynamic_tail]\n${m.dynamic_tail_preview}` : '';
  const toolCalls = m.tool_calls ? `\n\n[tool_calls]\n${JSON.stringify(m.tool_calls, null, 2)}` : '';
  return `<div class="item">#${esc(m.idx)} ${esc(m.role)} · ${esc(m.content_kind)} · chars=${esc(m.text_chars ?? '')}
${esc(m.text_preview || '')}${esc(stable)}${esc(dynamic)}${esc(toolCalls)}</div>`;
}

function fmtMs(v) {
  if (v === null || v === undefined) return '-';
  return `${(Number(v) / 1000).toFixed(2)}s`;
}

function downloadJson() {
  if (!lastReport) return;
  const blob = new Blob([JSON.stringify(lastReport, null, 2)], { type: 'application/json' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${lastReport.scenario || 'scenario-suite-report'}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

loadPreset('main');
</script>
</body>
</html>
"""
