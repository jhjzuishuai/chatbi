/* ============================================================
   views/audit.js — 安全审计
   ============================================================ */
import { qs, escapeHtml, icon, fmtTime, fmtPct, truncate } from '../core.js';
import { api, safe } from '../api.js';
import { card, badge, statCard, dataTable, note, emptyState } from '../components.js';
import { barChart, ringChart } from '../charts.js';

export const title = '安全审计';
export const subtitle = '被拦截的危险 SQL、原因分布与留痕';

let status = '';
let data = null;

function severityBadge(level) {
  const map = { high: ['高危', 'red'], medium: ['中危', 'amber'], low: ['低危', 'gray'] };
  const [label, tone] = map[level] || ['未知', 'gray'];
  return badge(label, tone);
}

export async function render(container) {
  container.innerHTML = `
    <div id="auditStats" class="grid cols-4"></div>
    <div class="grid cols-1-2 section-gap">
      <section class="card">
        <div class="card-head"><h2>${icon('shield', 15)} 拦截概览</h2></div>
        <div id="ringBox"></div>
      </section>
      <section class="card">
        <div class="card-head"><h2>拦截原因分布</h2><span class="text-muted" style="font-size:11px">按原因分组</span></div>
        <div id="reasonBox" class="chart-box"></div>
      </section>
    </div>
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('lock', 15)} 审计事件</h2>
        <div class="row" style="gap:8px">
          <select class="select" id="auditFilter" style="width:120px">
            <option value="">全部状态</option>
            <option value="ok">仅已执行</option>
            <option value="blocked">仅已拦截</option>
          </select>
          <button class="btn btn-sm" id="auditRefresh">${icon('refresh', 13)} 刷新</button>
        </div>
      </div>
      <div id="auditTable">${emptyState('加载中…', '')}</div>
    </section>
    <div class="section-gap">${note('审计与查询历史分开留痕：历史回答「问了什么、返回几行」，审计回答「谁在什么时候试图执行什么 SQL、为什么被拦」。危险 SQL 一律不进缓存，每次都重新校验。', '')}</div>`;

  const load = async () => {
    qs('#auditTable', container).innerHTML = `<div class="skeleton" style="height:160px"></div>`;
    data = await safe(() => api.audit(100, status), null);
    if (!data) return;
    const s = data.stats || {};
    qs('#auditStats', container).innerHTML = [
      statCard({ label: '审计事件总数', value: s.total ?? 0, hint: '含执行与被拦截', ico: 'activity', tint: 'blue' }),
      statCard({ label: '被拦截', value: s.blocked ?? 0, hint: '未进入执行节点', ico: 'shield', tint: 'red' }),
      statCard({ label: '拦截率', value: fmtPct(s.block_rate ?? 0), hint: '拦截数 / 总事件数', ico: 'lock', tint: 'amber' }),
      statCard({ label: '高危事件', value: s.by_severity?.high ?? 0, hint: 'DDL / DML / 多语句等', ico: 'alert', tint: 'purple' }),
    ].join('');

    qs('#ringBox', container).innerHTML = `<div class="score-ring" style="justify-content:center;padding:6px 0">
      ${ringChart(s.block_rate ?? 0, { label: '拦截率', color: '#d92d20' })}
      <div class="sr-body"><strong>${s.allowed ?? 0} 条已执行</strong><span>${s.blocked ?? 0} 条被拦截</span>
        <span style="display:block;margin-top:6px">${badge('只读闸门生效', 'green')}</span></div>
    </div>`;

    const reasons = s.by_reason || [];
    qs('#reasonBox', container).innerHTML = reasons.length
      ? barChart(reasons.map((r) => ({ label: truncate(r.reason, 12), value: r.count })))
      : `<div class="empty">${icon('check', 34)}<div class="empty-title">暂无拦截记录</div>
          <div class="empty-desc">可以在智能问答页点「演示危险 SQL 拦截」验证</div></div>`;

    const events = data.events || [];
    qs('#auditTable', container).innerHTML = dataTable([
      { key: 'created_at', label: '时间', render: (r) => `<span class="mono" style="font-size:11px">${fmtTime(r.created_at)}</span>` },
      { key: 'status', label: '状态', render: (r) => r.status === 'ok' ? badge('已执行', 'green', true) : badge('已拦截', 'red', true) },
      { key: 'severity', label: '级别', render: (r) => severityBadge(r.severity) },
      { key: 'question', label: '问题', render: (r) => escapeHtml(truncate(r.question, 26)) },
      { key: 'sql', label: 'SQL', render: (r) => `<span class="sql-snippet" title="${escapeHtml(r.sql || '')}">${escapeHtml(truncate(r.sql || '—', 46))}</span>` },
      { key: 'reason_label', label: '原因', render: (r) => escapeHtml(r.reason_label || '—') },
      { key: 'source', label: '来源', render: (r) => `<span class="pill">${escapeHtml(r.source || '—')}</span>` },
    ], events, { compact: true, scroll: true, emptyTitle: '暂无审计事件' });
  };

  qs('#auditFilter', container).onchange = (e) => { status = e.target.value; load(); };
  qs('#auditRefresh', container).onclick = load;
  await load();
}
