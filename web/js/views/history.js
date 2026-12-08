/* ============================================================
   views/history.js — 查询历史
   ============================================================ */
import { qs, escapeHtml, icon, fmtTime, truncate } from '../core.js';
import { api, safe } from '../api.js';
import { card, badge, dataTable, modal, toast, bindCopyButtons, emptyState } from '../components.js';
import { renderChart } from '../charts.js';

export const title = '查询历史';
export const subtitle = '每次问答的 SQL、状态与结果集';

let filter = 'all';
let limit = 30;
let rows = [];

function tabsHtml() {
  const items = [['all', '全部'], ['ok', '已执行'], ['blocked', '已拦截']];
  return `<div class="tabs" id="historyTabs">${items.map(([k, label]) =>
    `<button class="tab ${filter === k ? 'active' : ''}" data-filter="${k}">${label}</button>`
  ).join('')}</div>`;
}

function filtered() {
  return filter === 'all' ? rows : rows.filter((r) => r.status === filter);
}

function resultModal(record, detail) {
  const cols = detail.columns || [];
  const table = dataTable(cols.map((c) => ({ key: c, label: c })), detail.rows || [],
    { compact: true, scroll: true, emptyTitle: '没有数据行' });
  const body = `
    <dl class="kv" style="margin-bottom:14px">
      <dt>问题</dt><dd>${escapeHtml(record.question)}</dd>
      <dt>时间</dt><dd>${fmtTime(record.created_at)}</dd>
      <dt>状态</dt><dd>${record.status === 'ok' ? badge('已执行', 'green') : badge('已拦截', 'red')}</dd>
      <dt>返回行数</dt><dd>${record.row_count ?? 0}</dd>
      ${record.reason ? `<dt>拦截原因</dt><dd>${escapeHtml(record.reason)}</dd>` : ''}
    </dl>
    <div class="code-head"><span>SQL</span><button class="link-btn" data-copy-sql="${escapeHtml(record.sql || '')}">复制</button></div>
    <pre class="code-block" style="margin-bottom:14px">${escapeHtml(record.sql || '—')}</pre>
    <h4 style="font-size:13px;margin:14px 0 8px">可视化</h4>
    <div class="chart-box" style="border:1px solid var(--border);border-radius:8px;padding:8px">${renderChart(detail.chart)}</div>
    <h4 style="font-size:13px;margin:16px 0 8px">结果明细</h4>
    ${table}`;
  const m = modal({ title: '查询详情', body, width: '780px' });
  bindCopyButtons(m);
}

export async function render(container) {
  container.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>${icon('clock', 15)} 历史记录</h2>
        <div class="row" style="gap:8px">
          <select class="select" id="historyLimit" style="width:110px">
            <option value="20">最近 20 条</option>
            <option value="30" selected>最近 30 条</option>
            <option value="50">最近 50 条</option>
            <option value="100">最近 100 条</option>
          </select>
          <button class="btn btn-sm" id="historyRefresh">${icon('refresh', 13)} 刷新</button>
        </div>
      </div>
      ${tabsHtml()}
      <div id="historyTable">${emptyState('加载中…', '')}</div>
    </section>`;

  const paint = () => {
    const list = filtered();
    qs('#historyTable', container).innerHTML = dataTable([
      { key: 'created_at', label: '时间', render: (r) => `<span class="mono" style="font-size:11px">${fmtTime(r.created_at)}</span>` },
      { key: 'question', label: '问题', render: (r) => `<span class="cell-strong">${escapeHtml(truncate(r.question, 36))}</span>` },
      { key: 'status', label: '状态', render: (r) => r.status === 'ok' ? badge('已执行', 'green', true) : badge('已拦截', 'red', true) },
      { key: 'sql', label: 'SQL', render: (r) => `<span class="mono" style="font-size:10.5px;color:var(--muted)">${escapeHtml(truncate(r.sql || '—', 42))}</span>` },
      { key: 'row_count', label: '行数', align: 'right' },
      {
        key: 'trace_id', label: '操作', render: (r) => `<div class="row" style="gap:6px">
          <button class="link-btn" data-view="${escapeHtml(r.trace_id)}">查看</button>
          <a class="link-btn" href="#/chat?q=${encodeURIComponent(r.question)}">重问</a>
        </div>`,
      },
    ], list, { compact: true, scroll: true, emptyTitle: '没有符合条件的记录' });

    qs('#historyTable', container).querySelectorAll('[data-view]').forEach((btn) => {
      btn.onclick = async () => {
        const tid = btn.dataset.view;
        const record = rows.find((r) => r.trace_id === tid);
        const detail = await safe(() => api.result(tid), null);
        if (!record || !detail) { toast({ type: 'error', title: '加载失败', message: '记录不存在或已清理' }); return; }
        resultModal(record, detail);
      };
    });
  };

  const load = async () => {
    qs('#historyTable', container).innerHTML = `<div class="skeleton" style="height:160px"></div>`;
    const data = await safe(() => api.history(limit), { items: [] });
    rows = data.items || [];
    paint();
  };

  qs('#historyTabs', container).querySelectorAll('[data-filter]').forEach((btn) => {
    btn.onclick = () => {
      filter = btn.dataset.filter;
      qs('#historyTabs', container).querySelectorAll('[data-filter]').forEach((b) => b.classList.toggle('active', b === btn));
      paint();
    };
  });
  qs('#historyLimit', container).onchange = (e) => { limit = Number(e.target.value); load(); };
  qs('#historyRefresh', container).onclick = load;
  await load();
}
