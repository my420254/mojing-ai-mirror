"""Scenario replay admin page."""

from __future__ import annotations


SCENARIO_HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Mojing Agent Replay Lab</title>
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
  padding: 0 20px;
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
input, textarea {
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
  min-height: 76px;
  resize: vertical;
  line-height: 1.55;
}
label { display: block; margin: 0 0 5px; font-size: 12px; color: #7d8598; }
pre {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 12px;
  line-height: 1.55;
  color: #b7c0d4;
}
.toolbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.shell { display: grid; grid-template-rows: auto minmax(0, 1fr); height: calc(100vh - 54px); }
.config {
  padding: 14px 18px;
  display: grid;
  grid-template-columns: 150px minmax(300px, 1.25fr) 210px 180px 120px auto;
  gap: 12px;
  align-items: end;
  border-bottom: 1px solid #2b2f3a;
  background: #14161b;
}
.workspace {
  display: grid;
  grid-template-columns: 520px minmax(0, 1fr);
  min-height: 0;
}
.left, .right { overflow: auto; padding: 16px; }
.left { border-right: 1px solid #2b2f3a; background: #14161b; }
.section, .turn-card {
  border: 1px solid #2b2f3a;
  background: #181b22;
  border-radius: 8px;
}
.section { padding: 14px; margin-bottom: 14px; }
.section h2 { margin: 0 0 10px; font-size: 13px; color: #9da6ba; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.turn-list { display: grid; gap: 10px; }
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
.turn-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 82px;
  gap: 8px;
  align-items: end;
}
.media-input {
  margin-top: 8px;
  font-family: "JetBrains Mono", "Fira Code", monospace;
  font-size: 12px;
}
.small { font-size: 11px; color: #737d91; line-height: 1.5; }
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
.metric .v { margin-top: 5px; font-size: 15px; color: #dfe6f3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.turn-card { overflow: hidden; margin-bottom: 12px; }
.turn-title {
  display: flex;
  justify-content: space-between;
  align-items: center;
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
  grid-template-columns: 118px minmax(0, 1fr);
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
.preview-grid {
  display: grid;
  grid-template-columns: 70px minmax(0, 1fr) 110px;
  gap: 8px;
  align-items: start;
}
.preview-head {
  color: #778196;
  font-size: 11px;
  text-transform: uppercase;
}
.preview-cell {
  border-top: 1px solid #252b38;
  padding-top: 8px;
  min-width: 0;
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
input[type="file"] { padding: 7px; }
@media (max-width: 1500px) {
  .config { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .workspace { grid-template-columns: 460px minmax(0, 1fr); }
  .summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
</head>
<body>
<header>
  <h1>Mojing Agent Replay Lab</h1>
  <div class="toolbar">
    <button class="ghost" onclick="loadExample()">示例</button>
    <button class="ghost" onclick="location.href='/admin/editor'">Prompt Admin</button>
    <button class="ghost" onclick="location.href='/admin/lab'">Lab</button>
  </div>
</header>
<div class="shell">
  <div class="config">
    <div>
      <label>源 Tenant</label>
      <input id="source-tenant" placeholder="395">
    </div>
    <div>
      <label>源 Session Key</label>
      <input id="source-session" placeholder="main:session_395_1780476981576_T3X2ls">
    </div>
    <div>
      <label>快照时间（取该时间前）</label>
      <input id="snapshot-at" placeholder="2026/6/10 0:59:24">
    </div>
    <div>
      <label>测试 Tenant（可空）</label>
      <input id="test-tenant" placeholder="留空自动 test_xxx">
    </div>
    <div>
      <label>默认等待秒</label>
      <input id="default-wait" type="number" min="0" max="600" value="0">
    </div>
    <div class="toolbar">
      <button class="ghost" onclick="previewSnapshot()">预览快照</button>
      <button id="run" class="primary" onclick="runReplay()">运行</button>
      <button class="secondary" onclick="downloadJson()" id="download" disabled>导出</button>
    </div>
  </div>
  <div class="workspace">
    <div class="left">
      <div class="section">
        <h2>导入产品测试样本</h2>
        <div class="grid2">
          <div>
            <label>Excel 文件</label>
            <input id="xlsx-file" type="file" accept=".xlsx,.xlsm">
          </div>
          <div class="toolbar" style="align-items:end;">
            <button class="secondary" onclick="importXlsx()">导入 Excel</button>
            <button class="ghost" onclick="parseBulkText()">解析粘贴文本</button>
          </div>
        </div>
        <label style="margin-top:10px;">批量粘贴</label>
        <textarea id="bulk-text" placeholder="一行一轮；也支持 tab 分隔：发生时间[TAB]用户消息[TAB]图片URL[TAB]等待秒"></textarea>
        <div class="small">导入后会自动填充下方可编辑消息列表，并在右侧展示解析预览。图片 URL 可放在独立列，也可直接出现在任意文本里。</div>
      </div>

      <div class="section">
        <div class="toolbar" style="justify-content:space-between;margin-bottom:10px;">
          <h2 style="margin:0;">主 Agent 回放消息（可编辑）</h2>
          <div class="toolbar">
            <button class="ghost" onclick="addTurn()">加一轮</button>
            <button class="danger" onclick="clearTurns()">清空</button>
          </div>
        </div>
        <div id="turns" class="turn-list"></div>
        <div class="toolbar" style="margin-top:12px;">
          <span id="status" class="status"></span>
        </div>
      </div>

      <div class="section">
        <h2>Seed 补充 JSON（可选）</h2>
        <textarea id="extra-seed" spellcheck="false" placeholder='{"docs":{"USER.md":"..."}}'></textarea>
        <div class="small">页面会自动构造 seed.from_snapshot；这里仅用于追加或覆盖手写 seed。</div>
      </div>
    </div>

    <div class="right">
      <div id="results">
        <div class="section">
          <h2>结果</h2>
          <div class="empty">运行后展示每轮用户输入、Agent 回复、工具调用、runtime task、持久化会话和 prompt capture。</div>
        </div>
      </div>
    </div>
  </div>
</div>

<script>
let lastReport = null;
let importedMeta = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

function turnElements() {
  return [...document.querySelectorAll('#turns .turn-input')];
}

function addTurn(user = '', media = [], waitAfter = null, occurredAt = '') {
  const box = document.getElementById('turns');
  const idx = box.children.length + 1;
  if (idx > 200) return alert('最多 200 轮');
  const wait = waitAfter === null || waitAfter === undefined || waitAfter === ''
    ? document.getElementById('default-wait').value
    : waitAfter;
  const mediaText = Array.isArray(media) ? media.join('\n') : String(media || '');
  const div = document.createElement('div');
  div.className = 'turn-input';
  div.innerHTML = `
    <div class="turn-input-head">
      <span>Turn ${idx}${occurredAt ? ' · ' + esc(occurredAt) : ''}</span>
      <button class="ghost" onclick="this.closest('.turn-input').remove(); renumberTurns()">删除</button>
    </div>
    <div class="turn-row">
      <div>
        <label>User Query</label>
        <textarea class="turn-user" placeholder="输入用户 query">${esc(user)}</textarea>
      </div>
      <div>
        <label>等待秒</label>
        <input class="turn-wait" type="number" min="0" max="600" value="${esc(wait)}">
      </div>
    </div>
    <input class="media-input turn-media" placeholder="图片 URL，可多行或逗号分隔" value="${esc(mediaText)}">
    <input class="turn-time" type="hidden" value="${esc(occurredAt)}">
  `;
  box.appendChild(div);
}

function renumberTurns() {
  turnElements().forEach((el, i) => {
    const time = el.querySelector('.turn-time').value;
    el.querySelector('.turn-input-head span').textContent = `Turn ${i + 1}${time ? ' · ' + time : ''}`;
  });
}

function clearTurns() {
  document.getElementById('turns').innerHTML = '';
}

function readExtraSeed() {
  const raw = document.getElementById('extra-seed').value.trim();
  if (!raw) return {};
  return JSON.parse(raw);
}

function mergeSeed(base, extra) {
  const seed = { ...extra };
  seed.from_snapshot = {
    ...(extra.from_snapshot || {}),
    ...base.from_snapshot,
  };
  return seed;
}

function readTurns() {
  return turnElements().map(el => {
    const user = el.querySelector('.turn-user').value.trim();
    const mediaRaw = el.querySelector('.turn-media').value.trim();
    const media = mediaRaw ? mediaRaw.split(/[\n,，]/).map(s => s.trim()).filter(Boolean) : [];
    const wait = el.querySelector('.turn-wait').value;
    return {
      user,
      media,
      wait_after_s: wait === '' ? 0 : Number(wait),
    };
  }).filter(t => t.user || t.media.length);
}

function buildSnapshotSeed() {
  const tenant = document.getElementById('source-tenant').value.trim();
  const session = normalizeSessionKey(document.getElementById('source-session').value.trim());
  const snapshotAt = document.getElementById('snapshot-at').value.trim();
  if (!tenant || !session || !snapshotAt) return {};
  return {
    from_snapshot: {
      tenant,
      session,
      snapshot_at: snapshotAt,
      include_snapshot_message: false,
      profile_limit: 3,
      diary_limit: 2,
      image_limit: 3,
      force: false,
    }
  };
}

function normalizeSessionKey(value) {
  const session = String(value || '').trim();
  if (session && !session.includes(':')) return 'main:' + session;
  return session;
}

async function previewSnapshot() {
  const status = document.getElementById('status');
  const tenant = document.getElementById('source-tenant').value.trim();
  const session = normalizeSessionKey(document.getElementById('source-session').value.trim());
  const snapshotAt = document.getElementById('snapshot-at').value.trim();
  if (!tenant || !session || !snapshotAt) {
    return alert('请先填写源 Tenant、源 Session Key 和快照时间');
  }
  status.textContent = '快照预览中...';
  document.getElementById('results').innerHTML = '<div class="section"><h2>快照预览</h2><div class="empty">正在读取数据库状态，不会写入或克隆数据。</div></div>';
  try {
    const res = await fetch('/admin/scenario/snapshot-preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tenant_key: tenant, session_key: session, snapshot_at: snapshotAt }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    lastReport = data;
    renderSnapshotPreview(data);
    document.getElementById('download').disabled = false;
    status.textContent = `快照预览完成：cutoff=${data.source?.msg_seq_cutoff ?? '-'}`;
  } catch (err) {
    status.textContent = '快照预览失败';
    document.getElementById('results').innerHTML = `<div class="section"><h2>错误</h2><pre>${esc(err.message)}</pre></div>`;
  }
}

function renderSnapshotPreview(data) {
  const source = data.source || {};
  document.getElementById('results').innerHTML = `
    <div class="summary">
      <div class="metric"><div class="k">Tenant</div><div class="v">${esc(source.tenant_key)}</div></div>
      <div class="metric"><div class="k">Session</div><div class="v">${esc(source.session_key)}</div></div>
      <div class="metric"><div class="k">Snapshot</div><div class="v">${esc(source.snapshot_at)}</div></div>
      <div class="metric"><div class="k">Cutoff Seq</div><div class="v">${esc(source.msg_seq_cutoff)}</div></div>
      <div class="metric"><div class="k">Messages</div><div class="v">${esc(data.messages?.count_before_cutoff ?? 0)}</div></div>
    </div>
    <div class="section"><h2>Session / Journey</h2>${renderJson({ session: data.session, tenant_state: data.tenant_state })}</div>
    <div class="section"><h2>历史消息（展示最后 ${esc(data.messages?.showing_last ?? 0)} 条）</h2>${renderPreviewMessages(data.messages?.items || [])}</div>
    <div class="section"><h2>USER.md / SOUL.md 等文档</h2>${renderNamedJsonList(data.documents || [], 'doc_name')}</div>
    <div class="section"><h2>Memory</h2>${renderNamedJsonList(data.memories || [], 'topic')}</div>
    <div class="section"><h2>皮肤画像</h2>${renderNamedJsonList(data.skin_profiles || [], 'profile_id')}</div>
    <div class="section"><h2>肌肤日记</h2>${renderNamedJsonList(data.skin_diaries || [], 'id')}</div>
    <div class="section"><h2>护肤柜产品</h2>${renderNamedJsonList(data.cabinet_products || [], 'product_name')}</div>
    <div class="section"><h2>深度报告</h2>${renderNamedJsonList(data.deep_reports || [], 'report_id')}</div>
    <div class="section"><h2>图片分析任务</h2>${renderNamedJsonList(data.image_jobs || [], 'job_id')}</div>
  `;
}

function renderPreviewMessages(items) {
  if (!items.length) return '<div class="empty">no message before snapshot</div>';
  return `<div class="list">${items.map(m => `
    <div class="item">#${esc(m.seq)} · ${esc(m.role)}${m.tool_name ? ' · ' + esc(m.tool_name) : ''} · ${esc(m.created_at || '')}
${esc(m.content || '')}</div>
  `).join('')}</div>`;
}

function renderNamedJsonList(items, key) {
  if (!items.length) return '<div class="empty">empty</div>';
  return `<div class="list">${items.map(item => `
    <details>
      <summary>${esc(item[key] ?? '(row)')}</summary>
      <div>${renderJson(item)}</div>
    </details>
  `).join('')}</div>`;
}

function renderImportPreview(data) {
  const turns = data.turns || [];
  const detected = data.detected || {};
  const skipped = data.skipped_rows || [];
  const rawRows = data.raw_rows || [];
  const turnRows = turns.slice(0, 80).map((t, i) => `
    <div class="preview-cell">#${i + 1}<br><span class="small">row ${esc(t.row || '-')}</span></div>
    <div class="preview-cell">${esc(t.user || '(仅图片/附件)')}${t.media?.length ? '\n\n' + esc(t.media.join('\n')) : ''}</div>
    <div class="preview-cell">${esc(t.occurred_at || '-')}${Number(t.wait_after_s || 0) ? '\nwait ' + esc(t.wait_after_s) + 's' : ''}</div>
  `).join('');
  const rawPreview = rawRows.slice(0, 12).map(r => `row ${r.row}: ${r.values.map(v => v || '(空)').join(' | ')}`).join('\n');
  const skippedPreview = skipped.slice(0, 12).map(r => `row ${r.row} · ${r.reason}: ${r.values.map(v => v || '(空)').join(' | ')}`).join('\n');
  document.getElementById('results').innerHTML = `
    <div class="summary">
      <div class="metric"><div class="k">Sheet</div><div class="v">${esc(data.sheet || '-')}</div></div>
      <div class="metric"><div class="k">Imported</div><div class="v">${esc(turns.length)}</div></div>
      <div class="metric"><div class="k">Rows</div><div class="v">${esc(data.row_count ?? 0)}</div></div>
      <div class="metric"><div class="k">Header Row</div><div class="v">${esc(data.header_row || '-')}</div></div>
      <div class="metric"><div class="k">Skipped</div><div class="v">${esc(skipped.length)}</div></div>
    </div>
    <div class="section">
      <h2>Excel 解析命中</h2>
      ${renderJson({
        headers: data.headers || [],
        detected,
      })}
    </div>
    <div class="section">
      <h2>导入消息预览（左侧可逐条修改）</h2>
      ${turnRows ? `<div class="preview-grid">
        <div class="preview-head">Turn</div>
        <div class="preview-head">User Query / Media</div>
        <div class="preview-head">Time</div>
        ${turnRows}
      </div>` : '<div class="empty">没有识别到可回放消息。请看下方原始行和跳过原因，通常是列名或角色列没有命中。</div>'}
    </div>
    <div class="section">
      <h2>原始行样例</h2>
      <pre>${esc(rawPreview || 'empty')}</pre>
    </div>
    ${skippedPreview ? `<div class="section"><h2>跳过行样例</h2><pre>${esc(skippedPreview)}</pre></div>` : ''}
  `;
}

function parseBulkText() {
  const raw = document.getElementById('bulk-text').value;
  const lines = raw.split(/\r?\n/).map(x => x.trim()).filter(Boolean);
  if (!lines.length) return;
  clearTurns();
  for (const line of lines) {
    const parts = line.split('\t').map(x => x.trim());
    let occurredAt = '';
    let user = line;
    let media = [];
    let wait = document.getElementById('default-wait').value;
    if (parts.length >= 2) {
      occurredAt = parts[0];
      user = parts[1] || '';
      media = extractUrls(parts.slice(2).join(' '));
      const maybeWait = parts[3];
      if (maybeWait && !Number.isNaN(Number(maybeWait))) wait = Number(maybeWait);
    } else {
      media = extractUrls(line);
      user = line.replace(/https?:\/\/\S+/g, '').trim();
    }
    addTurn(user, media, wait, occurredAt);
  }
  const data = { sheet: '粘贴文本', row_count: lines.length, turns: readTurns(), headers: ['发生时间', '用户消息', '图片URL', '等待秒'], raw_rows: lines.slice(0, 30).map((line, i) => ({ row: i + 1, values: [line] })), skipped_rows: [] };
  importedMeta = data;
  renderImportPreview(data);
  document.getElementById('status').textContent = `已解析 ${turnElements().length} 轮，可在下方逐条编辑`;
}

function extractUrls(text) {
  return [...String(text || '').matchAll(/https?:\/\/[^\s,，;；)）]+/g)].map(m => m[0]);
}

async function importXlsx() {
  const input = document.getElementById('xlsx-file');
  const file = input.files && input.files[0];
  if (!file) return alert('请选择 Excel 文件');
  const status = document.getElementById('status');
  status.textContent = 'Excel 解析中...';
  const form = new FormData();
  form.append('file', file);
  try {
    const res = await fetch('/admin/scenario/import-xlsx', { method: 'POST', body: form });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    importedMeta = data;
    clearTurns();
    (data.turns || []).forEach(t => addTurn(t.user || '', t.media || [], t.wait_after_s || 0, t.occurred_at || ''));
    renderImportPreview(data);
    status.textContent = `已导入 ${turnElements().length} 轮 · sheet=${data.sheet || '-'}，可在下方逐条编辑`;
  } catch (err) {
    status.textContent = '导入失败';
    alert(err.message);
  }
}

function loadExample() {
  document.getElementById('source-tenant').value = '395';
  document.getElementById('source-session').value = 'main:session_395_1780476981576_T3X2ls';
  document.getElementById('snapshot-at').value = '2026/6/10 0:59:24';
  document.getElementById('test-tenant').value = '';
  document.getElementById('default-wait').value = '0';
  clearTurns();
  addTurn(
    '最近618我想换防晒，帮我看看这一款适不适合我',
    ['https://mongjing-v1.tos-cn-guangzhou.volces.com/chat/images/session_395_1780476981576_T3X2ls/20260610/tmp_c86639cda0993ce5b151068e46e3cbb64d02b07b0adda024_1781024362235.jpg'],
    0,
    '2026/6/10 0:59:24'
  );
}

async function runReplay() {
  const btn = document.getElementById('run');
  const status = document.getElementById('status');
  const turns = readTurns();
  if (!turns.length) return alert('至少需要一轮用户消息或图片 URL');

  let seed = {};
  try {
    seed = mergeSeed(buildSnapshotSeed(), readExtraSeed());
  } catch (err) {
    alert('Seed JSON 不合法：' + err.message);
    return;
  }
  if (!seed.from_snapshot) {
    return alert('请填写源 Tenant、源 Session Key 和快照时间');
  }

  const payload = {
    tenant_key: document.getElementById('test-tenant').value.trim(),
    wait_side_effects_s: Number(document.getElementById('default-wait').value || 0),
    seed,
    windows: {
      main: { turns },
      skin_diary: { turns: [] },
      deep_report: { turns: [] },
    },
  };

  btn.disabled = true;
  status.textContent = '运行中...';
  document.getElementById('results').innerHTML = '<div class="section"><h2>结果</h2><div class="empty">回放运行中，请等待每轮 Agent 回复和后台等待窗口结束。</div></div>';
  try {
    const res = await fetch('/admin/scenario/suite/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    lastReport = data;
    renderReport(data);
    document.getElementById('download').disabled = false;
    status.textContent = `完成：${data.verdict || 'DONE'} · tenant=${data.tenant_key || ''}`;
  } catch (err) {
    status.textContent = '运行失败';
    document.getElementById('results').innerHTML = `<div class="section"><h2>错误</h2><pre>${esc(err.message)}</pre></div>`;
  } finally {
    btn.disabled = false;
  }
}

function renderReport(report) {
  const main = report.windows?.main || {};
  const turns = main.turns || [];
  const session = report.sessions?.main || {};
  document.getElementById('results').innerHTML = `
    <div class="summary">
      <div class="metric"><div class="k">Tenant</div><div class="v">${esc(report.tenant_key)}</div></div>
      <div class="metric"><div class="k">Session</div><div class="v">${esc(main.session_key || '-')}</div></div>
      <div class="metric"><div class="k">Verdict</div><div class="v">${esc(main.verdict || report.verdict)}</div></div>
      <div class="metric"><div class="k">Turns</div><div class="v">${turns.length}</div></div>
      <div class="metric"><div class="k">Run Dir</div><div class="v">${esc(report.run_dir)}</div></div>
    </div>
    <div class="section">
      <h2>会话窗口</h2>
      ${renderSessionMessages(session)}
    </div>
    ${turns.map(renderTurn).join('') || '<div class="section"><div class="empty">没有运行结果</div></div>'}
  `;
}

function renderSessionMessages(session) {
  const messages = session.recent_messages || [];
  if (!messages.length) return '<div class="empty">no persisted message</div>';
  return `<div class="list">${messages.map(m => `
    <div class="item">#${esc(m.seq)} · ${esc(m.role)}${m.tool_name ? ' · ' + esc(m.tool_name) : ''}
${esc(m.created_at || '')}
${esc(m.content || '(non-text/tool message)')}</div>
  `).join('')}</div>`;
}

function renderTurn(t) {
  return `
    <div class="turn-card">
      <div class="turn-title">
        <span>Turn ${esc(t.turn)} · ${esc(t.phase || 'measured')}</span>
        <span class="${t.verdict === 'FAIL' ? 'badge fail' : 'badge'}">${esc(t.verdict || 'DONE')}</span>
      </div>
      <div class="turn-body">
        <div class="block"><h3>User</h3><div class="text">${esc(t.user || '')}</div></div>
        <div class="block"><h3>Assistant</h3><div class="text">${esc(t.reply_preview || '(empty)')}</div></div>
        <div class="block"><h3>Timing</h3>${renderTiming(t.timing || {}, t.first_token_reply)}</div>
        <div class="block"><h3>Tools</h3>${renderTools(t.tools || [])}</div>
        <div class="block"><h3>Runtime Tasks</h3>${renderJson(t.runtime_tasks_created || [])}</div>
        <details ${Number(t.turn) === 1 ? 'open' : ''}>
          <summary>Prompt Capture</summary>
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

function renderTools(tools) {
  if (!tools.length) return '<div class="empty">no tool called</div>';
  return `<div class="list">${tools.map(x => `
    <div class="item">- ${esc(x.tool_name)} | ok=${esc(x.ok)} | action=${esc(x.action || '-')} | status=${esc(x.status || '-')} | ${esc(x.duration_ms)}ms
arguments=${esc(JSON.stringify(x.arguments || {}, null, 2))}
result=${esc(JSON.stringify(x.result || {}, null, 2))}
${x.error ? 'error=' + esc(x.error) : ''}</div>
  `).join('')}</div>`;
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
  return `<div class="item">#${esc(m.idx)} ${esc(m.role)} · ${esc(m.content_kind)} · chars=${esc(m.text_chars ?? '')}
${esc(m.text_preview || '')}${esc(stable)}${esc(dynamic)}</div>`;
}

function renderJson(value) {
  return `<pre>${esc(JSON.stringify(value, null, 2))}</pre>`;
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
  a.download = `${lastReport.scenario || 'scenario-replay-report'}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

addTurn();
</script>
</body>
</html>
"""
