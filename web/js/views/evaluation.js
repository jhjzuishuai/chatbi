/* ============================================================
   views/evaluation.js — 评测看板
   ============================================================ */
import { qs, escapeHtml, icon, fmtPct, fmtDuration } from '../core.js';
import { api, safe } from '../api.js';
import { statCard, card, badge, dataTable, note, toast } from '../components.js';
import { barChart, deltaBars, ringChart } from '../charts.js';

export const title = '评测看板';
export const subtitle = '把「感觉检索准」变成可复现的数字';

let activeTab = 'schema';
let evalData = null;
let benchData = null;
let k = 4;

function tabsHtml() {
  const items = [['schema', 'Schema 检索'], ['sql', '端到端'], ['benchmark', '参数扫描']];
  return `<div class="tabs" id="evalTabs">${items.map(([t, label]) =>
    `<button class="tab ${activeTab === t ? 'active' : ''}" data-tab="${t}">${label}</button>`
  ).join('')}</div>`;
}

function scoreCards(data) {
  const s = data.schema_retrieval || {};
  const e = data.end_to_end || {};
  return `<div class="grid cols-3">
    ${statCard({ label: `Schema Recall@${s.k ?? k}`, value: fmtPct(s.recall_at_k ?? 0), hint: `${s.cases ?? 0} 条标注问题 · 期望表是否命中`, ico: 'search', tint: 'blue' })}
    ${statCard({ label: 'MRR（平均倒数排名）', value: String(s.mrr ?? 0), hint: '正确表排得越靠前分越高', ico: 'chart', tint: 'teal' })}
    ${statCard({ label: '端到端准确率', value: fmtPct(e.accuracy ?? 0), hint: `${e.passed ?? 0}/${e.cases ?? 0} 条用例结果正确`, ico: 'check', tint: 'purple' })}
  </div>`;
}

function schemaBody(data) {
  const s = data.schema_retrieval || {};
  const details = s.details || [];
  const ranks = details.map((d, i) => ({ label: `#${i + 1}`, value: d.rank || 0 }));
  const chart = barChart(ranks);
  const table = dataTable([
    { key: 'query', label: '标注问题', render: (r) => escapeHtml(r.query) },
    { key: 'expected', label: '期望表', render: (r) => `<span class="pill primary">${escapeHtml(r.expected)}</span>` },
    { key: 'rank', label: '命中排名', render: (r) => r.rank
      ? `<span class="case-pass">第 ${r.rank} 位</span>` : '<span class="case-fail">未命中</span>' },
    { key: 'top1', label: 'Top1 表', render: (r) => `<span class="mono">${escapeHtml(r.top1 || '—')}</span>` },
  ], details, { compact: true, scroll: true });
  return `<div class="grid cols-2">
    <section class="card"><div class="card-head"><h2>各用例命中排名</h2>${badge(`k=${s.k}`, 'blue')}</div>
      <div class="chart-box">${chart}</div>
      <div class="text-muted" style="font-size:11px;margin-top:8px">柱子越矮表示正确表排名越靠前；0 表示未命中。</div>
    </section>
    <section class="card"><div class="card-head"><h2>标注集明细</h2></div>${table}</section>
  </div>`;
}

function sqlBody(data) {
  const e = data.end_to_end || {};
  const details = e.details || [];
  return card({
    title: '端到端用例', subtitle: '生成 SQL → 安全校验 → 只读执行 → 与期望结果比对',
    body: dataTable([
      { key: 'question', label: '问题', render: (r) => escapeHtml(r.question) },
      { key: 'label', label: '期望', render: (r) => `<span class="mono" style="font-size:11px">${escapeHtml(r.label)}</span>` },
      { key: 'status', label: '状态', render: (r) => r.status === 'ok' ? badge('已执行', 'green') : badge('已拦截', 'red') },
      { key: 'passed', label: '结果', render: (r) => r.passed
        ? '<span class="case-pass">✓ 通过</span>' : '<span class="case-fail">✗ 未通过</span>' },
      { key: 'first_row', label: '首行', render: (r) => `<span class="mono" style="font-size:10.5px">${escapeHtml(JSON.stringify(r.first_row ?? {}))}</span>` },
    ], details, { compact: true, scroll: true }),
  });
}

function benchmarkBody(data) {
  const results = data.results || [];
  const rowsHtml = results.map((r) => `<div class="bench-row ${r.label === data.best?.label ? 'best' : ''}">
    <span class="br-label">${escapeHtml(r.label)}</span>
    <span><span class="progress" style="width:100%"><i style="width:${Math.max(2, r.recall_at_k * 100)}%"></i></span></span>
    <span class="br-num">${r.recall_at_k}</span>
    <span class="br-num">${r.mrr}</span>
  </div>`).join('');
  return `<div class="grid cols-2-1">
    <section class="card">
      <div class="card-head"><h2>参数扫描对比</h2>${badge(`${results.length} 组配置`, 'blue')}</div>
      <div style="display:grid;grid-template-columns:100px 1fr 64px 64px;gap:10px;font-size:11px;color:var(--muted);padding-bottom:6px">
        <span>配置</span><span>Recall 相对基线</span><span style="text-align:right">Recall</span><span style="text-align:right">MRR</span>
      </div>
      ${rowsHtml || '<div class="empty">暂无扫描结果</div>'}
      <div class="divider"></div>
      <div class="chart-box">${deltaBars(results.map((r) => ({
        label: r.label,
        recall_delta: Number((r.recall_at_k - (data.baseline?.recall_at_k ?? 0)).toFixed(3)),
      })))}</div>
    </section>
    <div class="stack">
      <section class="card">
        <div class="card-head"><h2>最优配置</h2>${badge('自动选出', 'green')}</div>
        <div class="score-ring">
          ${ringChart(data.best?.recall_at_k ?? 0, { label: 'Recall', color: '#0f9d58' })}
          <div class="sr-body"><strong>${escapeHtml(data.best?.label || '—')}</strong>
            <span>MRR ${data.best?.mrr ?? '—'} · 索引 ${data.best?.indexed_documents ?? '—'} 条</span></div>
        </div>
        <div class="divider"></div>
        <div style="font-size:11.5px;color:var(--text-2);line-height:1.75">${escapeHtml(data.conclusion || '')}</div>
      </section>
      <section class="card pad-sm">
        <div class="card-head"><h2 style="font-size:13px">扫描开销</h2></div>
        <dl class="kv" style="grid-template-columns:100px 1fr">
          <dt>标注用例</dt><dd>${data.cases ?? '—'} 条</dd>
          <dt>配置组数</dt><dd>${results.length} 组</dd>
          <dt>基线</dt><dd>${escapeHtml(data.baseline?.label || '—')}</dd>
          <dt>平均构建</dt><dd>${results.length ? Math.round(results.reduce((s, r) => s + r.build_ms, 0) / results.length) + ' ms' : '—'}</dd>
        </dl>
      </section>
    </div>
  </div>`;
}

function paint() {
  qs('#evalTabs').querySelectorAll('[data-tab]').forEach((b) => b.classList.toggle('active', b.dataset.tab === activeTab));
  const body = qs('#evalBody');
  if (activeTab === 'schema') body.innerHTML = evalData ? schemaBody(evalData) : '<div class="card"><div class="skeleton" style="height:180px"></div></div>';
  else if (activeTab === 'sql') body.innerHTML = evalData ? sqlBody(evalData) : '<div class="card"><div class="skeleton" style="height:180px"></div></div>';
  else body.innerHTML = benchData ? benchmarkBody(benchData) : '<div class="card"><div class="skeleton" style="height:220px"></div><div style="margin-top:10px;font-size:12px;color:var(--muted)">正在扫描 8 组参数配置…</div></div>';
}

export async function render(container) {
  container.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>${icon('chart', 15)} 离线评测</h2>
        <div class="row" style="gap:8px">
          <select class="select" id="evalK" style="width:100px">
            ${[1, 2, 3, 4, 5, 6].map((v) => `<option value="${v}" ${v === k ? 'selected' : ''}>k = ${v}</option>`).join('')}
          </select>
          <button class="btn btn-primary btn-sm" id="evalRun">${icon('play', 13)} 重新评测</button>
        </div>
      </div>
      <div id="scoreRow" class="grid cols-3"></div>
    </section>
    <div class="section-gap">${tabsHtml()}</div>
    <div id="evalBody"><div class="card"><div class="skeleton" style="height:180px"></div></div></div>
    <div class="section-gap">${note('调 SCHEMA_TOP_K / EMBEDDING_DIM 后重跑评测，就能用数字说明检索优化效果；参数扫描会自动给出多组配置的对比与推荐默认值。', '')}</div>`;

  const runEval = async () => {
    qs('#scoreRow', container).innerHTML = '<div class="skeleton" style="height:90px"></div>';
    evalData = await safe(() => api.evaluate(k), null);
    if (!evalData) return;
    qs('#scoreRow', container).innerHTML = scoreCards(evalData);
    paint();
  };

  const loadBench = async () => {
    if (benchData) { paint(); return; }
    benchData = await safe(() => api.benchmark(k), null);
    paint();
  };

  qs('#evalTabs', container).querySelectorAll('[data-tab]').forEach((btn) => {
    btn.onclick = () => {
      activeTab = btn.dataset.tab;
      paint();
      if (activeTab === 'benchmark') loadBench();
    };
  });
  qs('#evalK', container).onchange = (e) => { k = Number(e.target.value); benchData = null; runEval(); };
  qs('#evalRun', container).onclick = () => { benchData = null; runEval(); };
  await runEval();
}
