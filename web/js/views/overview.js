/* ============================================================
   views/overview.js — 系统概览
   ============================================================ */
import { qs, escapeHtml, icon, fmtPct } from '../core.js';
import { api, safe } from '../api.js';
import { statCard, card, badge, dataTable, emptyState, toast } from '../components.js';
import { barChart, sparkline } from '../charts.js';

export const title = '系统概览';
export const subtitle = '运行指标、链路状态与快捷入口';

const QUICKS = [
  { route: 'chat', ico: 'chat', tint: 'blue', name: '提一个数据问题', desc: '体验完整 Text2SQL 链路' },
  { route: 'schema', ico: 'database', tint: 'teal', name: '浏览数据字典', desc: '查看 5 张表与业务口径' },
  { route: 'evaluation', ico: 'chart', tint: 'purple', name: '查看评测结果', desc: 'Recall@k / MRR / 参数扫描' },
  { route: 'audit', ico: 'shield', tint: 'amber', name: '检查安全审计', desc: '被拦截的危险 SQL' },
];

export async function render(container) {
  container.innerHTML = `
    <div class="hero fade-in">
      <h2>用中文提问，直接查数据</h2>
      <p>Schema RAG 只索引表结构与业务口径（不索引业务数据行），LangGraph 把安全校验做成条件边，
         大模型生成的 SQL 经过只读闸门后才执行。零售销售样例库，与采购业务 CRUD 完全独立。</p>
      <div class="hero-actions">
        <a class="btn btn-solid btn-sm" href="#/chat">${icon('play', 14)} 开始提问</a>
        <a class="btn btn-sm" href="#/schema">查看数据字典</a>
        <a class="btn btn-sm" href="/docs" target="_blank" rel="noopener">API 文档 ↗</a>
      </div>
    </div>
    <div id="statRow" class="grid cols-4 section-gap"></div>
    <div class="grid cols-2-1 section-gap">
      <div class="stack">
        <section class="card">
          <div class="card-head"><h2>${icon('activity', 15)} 请求趋势</h2><span class="text-muted" style="font-size:11px">按天统计审计事件</span></div>
          <div id="trendBox" class="chart-box"><div class="skeleton" style="height:200px"></div></div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${icon('clock', 15)} 最近查询</h2>
            <a class="link-btn" href="#/history">全部历史 →</a></div>
          <div id="recentBox">${emptyState('加载中…', '')}</div>
        </section>
      </div>
      <div class="stack">
        <section class="card">
          <div class="card-head"><h2>${icon('zap', 15)} 快捷入口</h2></div>
          <div class="stack" style="gap:9px">
            ${QUICKS.map((q) => `<a class="quick-item" href="#/${q.route}">
              <span class="qi-ico tint-${q.tint}">${icon(q.ico, 16)}</span>
              <span><strong>${escapeHtml(q.name)}</strong><span>${escapeHtml(q.desc)}</span></span>
            </a>`).join('')}
          </div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${icon('layers', 15)} 技术链路</h2></div>
          <div class="flow-strip" style="flex-direction:column;align-items:stretch;gap:6px">
            <div class="flow-node"><b>01</b> 用户自然语言问题</div>
            <div class="flow-node"><b>02</b> Schema RAG（LangChain VectorStore）</div>
            <div class="flow-node"><b>03</b> LangGraph 五节点工作流</div>
            <div class="flow-node"><b>04</b> SQL 只读安全闸门</div>
            <div class="flow-node"><b>05</b> 结果表格 + 自动图表 + 引用</div>
          </div>
        </section>
        <section class="card pad-sm">
          <div class="card-head"><h2 style="font-size:13px">服务状态</h2></div>
          <div id="healthBox"><dl class="kv" style="grid-template-columns:96px 1fr"></dl></div>
        </section>
      </div>
    </div>`;

  const [metrics, audit, catalog, history, health] = await Promise.all([
    safe(() => api.metrics(), {}),
    safe(() => api.audit(50), { stats: {}, events: [] }),
    safe(() => api.catalog(), { overview: {} }),
    safe(() => api.history(6), { items: [] }),
    safe(() => api.health(), {}),
  ]);

  const cache = metrics.cache || {};
  const ov = catalog.overview || {};
  qs('#statRow', container).innerHTML = [
    statCard({ label: '累计查询', value: metrics.queries ?? 0, hint: `成功 ${metrics.succeeded ?? 0} · 拦截 ${metrics.blocked ?? 0}`, ico: 'activity', tint: 'blue' }),
    statCard({ label: '危险 SQL 拦截率', value: fmtPct(metrics.block_rate ?? 0), hint: '条件边直接终止，不进执行节点', ico: 'shield', tint: 'red' }),
    statCard({ label: '缓存命中率', value: fmtPct(cache.hit_rate ?? 0), hint: `已缓存 ${cache.size ?? 0} / ${cache.max_size ?? 0} 条`, ico: 'zap', tint: 'teal' }),
    statCard({ label: '元数据规模', value: ov.table_count ?? 0, hint: `${ov.field_count ?? 0} 字段 · ${ov.indexed_documents ?? 0} 条索引文档`, ico: 'database', tint: 'purple', suffix: '张表' }),
  ].join('');

  const days = audit.stats?.by_day || [];
  qs('#trendBox', container).innerHTML = days.length
    ? barChart(days.map((d) => ({ label: d.day, value: d.count })))
    : `<div class="empty">${icon('chart', 34)}<div class="empty-title">暂无趋势数据</div>
        <div class="empty-desc">产生查询后，这里会按天展示请求量</div></div>`;

  const items = history.items || [];
  qs('#recentBox', container).innerHTML = dataTable([
    { key: 'created_at', label: '时间', render: (r) => `<span class="mono" style="font-size:11px">${new Date(r.created_at * 1000).toLocaleString('zh-CN', { hour12: false }).slice(5)}</span>` },
    { key: 'question', label: '问题', render: (r) => escapeHtml(r.question) },
    { key: 'status', label: '状态', render: (r) => r.status === 'ok' ? badge('已执行', 'green', true) : badge('已拦截', 'red', true) },
    { key: 'row_count', label: '行数', align: 'right' },
  ], items, { compact: true, emptyTitle: '还没有查询记录' });

  qs('#healthBox', container).innerHTML = `<dl class="kv" style="grid-template-columns:96px 1fr">
    <dt>状态</dt><dd>${badge(health.status || '未知', health.status === 'ok' ? 'green' : 'amber', true)}</dd>
    <dt>版本</dt><dd>${escapeHtml(health.version || '—')}</dd>
    <dt>模式</dt><dd>${escapeHtml(health.mode || '—')}</dd>
    <dt>生成器</dt><dd>${escapeHtml(health.generator || '—')}</dd>
    <dt>数据表</dt><dd>${(health.tables || []).join('、') || '—'}</dd>
    <dt>索引文档</dt><dd>${health.schema_documents ?? '—'} 条</dd>
  </dl>`;
}
