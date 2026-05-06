"""Scenario Lab admin page."""

from __future__ import annotations


SCENARIO_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mojing Scenario Lab</title>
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
.shell { display: grid; grid-template-columns: 470px minmax(0, 1fr); height: calc(100vh - 54px); }
.left, .right { overflow: auto; padding: 18px; }
.left { border-right: 1px solid #2b2f3a; background: #14161b; }
.section {
  border: 1px solid #2b2f3a;
  background: #181b22;
  border-radius: 8px;
  padding: 14px;
  margin-bottom: 14px;
}
.section h2 {
  margin: 0 0 12px;
  font-size: 13px;
  color: #9da6ba;
  letter-spacing: .02em;
}
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
label { display: block; margin: 0 0 5px; font-size: 12px; color: #7d8598; }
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
  min-height: 72px;
  resize: vertical;
  line-height: 1.55;
  font-family: "JetBrains Mono", "Fira Code", monospace;
}
input:focus, select:focus, textarea:focus { border-color: #8b5cf6; }
.turn {
  border: 1px solid #303646;
  border-radius: 8px;
  padding: 10px;
  background: #11141a;
  margin-bottom: 10px;
}
.turn-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 12px;
  color: #7d8598;
}
.turn textarea { min-height: 58px; font-family: inherit; }
.media-input { margin-top: 8px; font-family: "JetBrains Mono", monospace; font-size: 12px; }
.actions { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
button {
  border: 0;
  border-radius: 6px;
  padding: 8px 13px;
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
.status { font-size: 12px; color: #8b95a8; }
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
.metric .v { margin-top: 5px; font-size: 16px; color: #dfe6f3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.turn-card {
  border: 1px solid #2b2f3a;
  background: #171a21;
  border-radius: 8px;
  margin-bottom: 14px;
  overflow: hidden;
}
.turn-title {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  background: #20242d;
  border-bottom: 1px solid #2b2f3a;
  font-size: 13px;
}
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
  grid-template-columns: 120px minmax(0, 1fr);
  gap: 5px 10px;
  font-family: "JetBrains Mono", monospace;
  font-size: 12px;
}
.kv div:nth-child(odd) { color: #758197; }
.list { display: grid; gap: 6px; font-family: "JetBrains Mono", monospace; font-size: 12px; }
.item {
  padding: 7px 8px;
  border-radius: 6px;
  background: #0d1016;
  border: 1px solid #252b38;
  white-space: pre-wrap;
  word-break: break-word;
}
.empty {
  color: #606b7d;
  font-style: italic;
  font-size: 12px;
}
pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  line-height: 1.55;
  color: #b7c0d4;
}
</style>
</head>
<body>
<header>
  <h1>Mojing Scenario Lab</h1>
  <div class="actions">
    <button class="ghost" onclick="loadPreset('novice')">新手期示例</button>
    <button class="ghost" onclick="loadPreset('history')">历史图片示例</button>
    <button class="ghost" onclick="location.href='/admin/editor'">Prompt Admin</button>
  </div>
</header>
<div class="shell">
  <div class="left">
    <div class="section">
      <h2>运行配置</h2>
      <div class="grid2">
        <div>
          <label>Agent</label>
          <select id="agent">
            <option value="main">main</option>
            <option value="skin_diary">skin_diary</option>
            <option value="deep_report">deep_report</option>
          </select>
        </div>
        <div>
          <label>Journey Stage</label>
          <select id="stage">
            <option value="novice">novice</option>
            <option value="explore">explore</option>
          </select>
        </div>
      </div>
      <div class="grid2" style="margin-top:10px;">
        <div>
          <label>Tenant Key（留空自动生成）</label>
          <input id="tenant" placeholder="test_user_001">
        </div>
        <div>
          <label>每轮后台等待秒数</label>
          <input id="wait" type="number" min="0" max="120" value="3">
        </div>
      </div>
    </div>

    <div class="section">
      <h2>Seed（可选 JSON）</h2>
      <textarea id="seed" spellcheck="false" placeholder='例如：{"skin_profile": true, "images": ["https://..."]}'>{}</textarea>
    </div>

    <div class="section">
      <h2>对话轮次</h2>
      <div id="turns"></div>
      <div class="actions">
        <button class="ghost" onclick="addTurn()">添加一轮</button>
        <button class="danger" onclick="clearTurns()">清空</button>
      </div>
    </div>

    <div class="actions">
      <button id="run" class="primary" onclick="runScenario()">一键运行</button>
      <button class="secondary" onclick="downloadJson()" id="download" disabled>导出 JSON</button>
      <span id="status" class="status"></span>
    </div>
  </div>

  <div class="right">
    <div id="results">
      <div class="section">
        <h2>结果</h2>
        <div class="empty">运行后这里会展示每轮回复、TTFT、工具调用、runtime task、文档变化、图片 job 和子 agent session 变化。</div>
      </div>
    </div>
  </div>
</div>

<script>
let lastReport = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function addTurn(user = '', media = '') {
  const box = document.getElementById('turns');
  const idx = box.children.length + 1;
  if (idx > 20) return alert('MVP 最多 20 轮');
  const div = document.createElement('div');
  div.className = 'turn';
  div.innerHTML = `
    <div class="turn-head">
      <span>Turn ${idx}</span>
      <button class="ghost" onclick="this.closest('.turn').remove(); renumberTurns()">删除</button>
    </div>
    <label>User Query</label>
    <textarea class="turn-user" placeholder="输入用户 query">${esc(user)}</textarea>
    <input class="media-input turn-media" placeholder="图片 URL，可多行" value="${esc(media)}">
  `;
  box.appendChild(div);
}

function renumberTurns() {
  [...document.querySelectorAll('.turn')].forEach((el, i) => {
    el.querySelector('.turn-head span').textContent = `Turn ${i + 1}`;
  });
}

function clearTurns() {
  document.getElementById('turns').innerHTML = '';
  addTurn();
}

function readSeed() {
  const raw = document.getElementById('seed').value.trim();
  if (!raw) return {};
  return JSON.parse(raw);
}

function readTurns() {
  return [...document.querySelectorAll('.turn')].map(el => {
    const user = el.querySelector('.turn-user').value.trim();
    const mediaRaw = el.querySelector('.turn-media').value.trim();
    const media = mediaRaw
      ? mediaRaw.split(/[\n,]/).map(s => s.trim()).filter(Boolean)
      : [];
    return { user, media };
  }).filter(t => t.user || t.media.length);
}

function loadPreset(name) {
  clearTurns();
  document.getElementById('seed').value = '{}';
  if (name === 'history') {
    document.getElementById('agent').value = 'main';
    document.getElementById('stage').value = 'explore';
    document.getElementById('turns').innerHTML = '';
    addTurn('你好');
    addTurn('你看看我脸颊上的痘印是不是有点明显？');
    addTurn('好，那我发一张正脸照，你帮我看看。', 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/test-photos/user290_face_20260406.png');
    addTurn('我最近睡得有点晚，额头这几颗是不是也和作息有关？');
    addTurn('你再看一下我之前那张照片，脸颊上的痘印是不是还挺明显的？');
    return;
  }
  document.getElementById('agent').value = 'main';
  document.getElementById('stage').value = 'novice';
  document.getElementById('turns').innerHTML = '';
  addTurn('你好');
  addTurn('我最近脸颊有点泛红，也有些痘印。');
  addTurn('我发一张照片，你先帮我看看。', 'https://mojing-photo-cat.tos-cn-guangzhou.volces.com/test-photos/user290_face_20260406.png');
}

async function runScenario() {
  const btn = document.getElementById('run');
  const status = document.getElementById('status');
  let seed = {};
  try {
    seed = readSeed();
  } catch (err) {
    alert('Seed JSON 不合法：' + err.message);
    return;
  }
  const turns = readTurns();
  if (!turns.length) {
    alert('至少填写一轮 query 或图片 URL');
    return;
  }
  btn.disabled = true;
  status.textContent = '运行中...';
  document.getElementById('results').innerHTML = '<div class="section"><h2>结果</h2><div class="empty">运行中，请等待完整生命周期结束。</div></div>';
  const payload = {
    agent: document.getElementById('agent').value,
    initial_stage: document.getElementById('stage').value,
    tenant_key: document.getElementById('tenant').value.trim(),
    wait_side_effects_s: Number(document.getElementById('wait').value || 0),
    seed,
    turns,
  };
  try {
    const res = await fetch('/admin/scenario/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    lastReport = data;
    renderReport(data);
    document.getElementById('download').disabled = false;
    status.textContent = `完成：${data.verdict || 'DONE'}`;
  } catch (err) {
    status.textContent = '运行失败';
    document.getElementById('results').innerHTML = `<div class="section"><h2>错误</h2><pre>${esc(err.message)}</pre></div>`;
  } finally {
    btn.disabled = false;
  }
}

function renderReport(report) {
  const turns = report.turns || [];
  const html = `
    <div class="summary">
      <div class="metric"><div class="k">Scenario</div><div class="v">${esc(report.scenario)}</div></div>
      <div class="metric"><div class="k">Agent</div><div class="v">${esc(report.agent)}</div></div>
      <div class="metric"><div class="k">Tenant</div><div class="v">${esc(report.tenant_key)}</div></div>
      <div class="metric"><div class="k">Turns</div><div class="v">${turns.length}</div></div>
      <div class="metric"><div class="k">Verdict</div><div class="v">${esc(report.verdict)}</div></div>
    </div>
    ${turns.map(renderTurn).join('')}
  `;
  document.getElementById('results').innerHTML = html;
}

function renderTurn(t) {
  const tools = t.tools || [];
  const tasks = t.runtime_tasks_created || [];
  const imageJobs = t.image_jobs_after || [];
  const docs = t.doc_delta?.docs || {};
  const sub = t.subagent_session_delta || {};
  const latestImage = imageJobs[0];
  return `
    <div class="turn-card">
      <div class="turn-title">
        <span>Turn ${t.turn} · ${esc(t.phase)}</span>
        <span class="${t.verdict === 'FAIL' ? 'badge fail' : 'badge'}">${esc(t.verdict || 'DONE')}</span>
      </div>
      <div class="turn-body">
        <div class="block"><h3>User</h3><div class="text">${esc(t.user)}</div></div>
        <div class="block"><h3>Assistant</h3><div class="text">${esc(t.reply || '(empty)')}</div></div>
        <div class="block">
          <h3>Timing</h3>
          <div class="kv">
            <div>TTFT</div><div>${fmtMs(t.ttft_ms)}</div>
            <div>Total</div><div>${fmtMs(t.total_ms)}</div>
          </div>
        </div>
        <div class="block"><h3>Tools</h3>${renderTools(tools)}</div>
        <div class="block"><h3>Runtime Tasks Created</h3>${renderTasks(tasks)}</div>
        <div class="block"><h3>Docs Changed</h3>${renderDocs(docs)}</div>
        <div class="block"><h3>Image Jobs</h3>${latestImage ? renderLatestImage(latestImage) : '<div class="empty">no image job</div>'}</div>
        <div class="block"><h3>Subagent Sessions</h3>${renderSubagents(sub)}</div>
      </div>
    </div>
  `;
}

function renderTools(tools) {
  if (!tools.length) return '<div class="empty">no tool called</div>';
  return `<div class="list">${tools.map(x => `
    <div class="item">- ${esc(x.tool_name)} | ok=${esc(x.ok)} | action=${esc(x.action || '-')} | status=${esc(x.status || '-')} | ${esc(x.duration_ms)}ms${x.result ? '\n' + esc(JSON.stringify(x.result, null, 2)) : ''}</div>
  `).join('')}</div>`;
}

function renderTasks(tasks) {
  if (!tasks.length) return '<div class="empty">no runtime task created</div>';
  return `<div class="list">${tasks.map(x => `
    <div class="item">- ${esc(x.task_type)} | ${esc(x.status)} | stream=${esc(x.stream_name || '-')} | id=${esc(x.task_id)}</div>
  `).join('')}</div>`;
}

function renderDocs(docs) {
  const names = Object.keys(docs);
  if (!names.length) return '<div class="empty">no docs tracked</div>';
  return `<div class="list">${names.map(name => {
    const d = docs[name] || {};
    return `<div class="item">- ${esc(name)}: ${d.changed ? 'changed' : 'no'} (${d.before_chars || 0} -> ${d.after_chars || 0})</div>`;
  }).join('')}</div>`;
}

function renderLatestImage(job) {
  return `<div class="kv">
    <div>latest status</div><div>${esc(job.status || '-')}</div>
    <div>focus</div><div>${esc(job.focus || '-')}</div>
    <div>job_id</div><div>${esc(job.job_id || '-')}</div>
    <div>updated_at</div><div>${esc(job.updated_at || '-')}</div>
  </div>`;
}

function renderSubagents(sub) {
  const names = Object.keys(sub);
  if (!names.length) return '<div class="empty">no subagent snapshot</div>';
  return `<div class="list">${names.map(name => {
    const d = sub[name] || {};
    return `<div class="item">- ${esc(name)}: +${esc(d.message_count_delta ?? 0)} messages (${esc(d.message_count_before ?? 0)} -> ${esc(d.message_count_after ?? 0)})</div>`;
  }).join('')}</div>`;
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
  a.download = `${lastReport.scenario || 'scenario-report'}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

loadPreset('novice');
</script>
</body>
</html>
"""
