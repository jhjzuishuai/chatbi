/* ============================================================
   views/chat.js — 智能问答（核心视图）
   SSE 节点级进度 / SQL 高亮 / 自动图表 / 结果表格 / 多轮会话
   ============================================================ */
import { qs, escapeHtml, icon, fmtDuration, truncate, debounce } from '../core.js';
import { api, streamQuery } from '../api.js';
import { store } from '../store.js';
import {
  card, badge, statusBadge, codeBlock, stepsLine, dataTable, emptyState,
  toast, bindCopyButtons, timelineItem, note,
} from '../components.js';
import { renderChart } from '../charts.js';

const EXAMPLES = [
  '一共有多少订单？',
  '已完成订单的总销售额是多少？',
  '按月统计销售额',
  '每个品类的销售额',
  '销量最高的商品',
  '各城市有多少客户',
  '客单价是多少？',
  '已完成订单有多少笔？',
];
const DEMO_QUESTION = '演示拦截：删除所有订单';

const NODE_TITLES = {
  retrieve_schema: 'Schema 检索', generate_sql: '生成 SQL', validate: '安全校验',
  revise: 'Agent 自纠', execute: '只读执行', reject: '拦截终止', summarize: '汇总答案',
};

export const title = '智能问答';
export const subtitle = '自然语言 → Schema RAG → LangGraph → 只读 SQL → 图表';

let controller = null;
let nodes = [];

function optionsHtml() {
  const s = store.get();
  return `
  <label class="switch"><input type="checkbox" id="optStream" ${s.useStream ? 'checked' : ''}> 流式节点进度</label>
  <label class="switch"><input type="checkbox" id="optCache" ${s.useCache ? 'checked' : ''}> 启用查询缓存</label>
  <label class="switch"><input type="checkbox" id="optFollowup" ${s.followupMode ? 'checked' : ''}> 多轮追问改写</label>`;
}

function layoutHtml() {
  return `
  <div class="grid cols-2-1">
    <div class="stack">
      <section class="ask-box">
        <div class="ask-input-row">
          <input class="input ask-input" id="qInput" placeholder="用中文提问，例如：已完成订单的总销售额是多少？" autocomplete="off">
          <button class="btn btn-primary btn-lg" id="askBtn">${icon('play', 15)} 查询</button>
        </div>
        <div class="ask-meta">
          ${optionsHtml()}
          <span class="spacer"></span>
          <span class="hint">Enter 发送 · Shift+Enter 换行</span>
        </div>
        <div class="example-label">示例问题</div>
        <div class="chips" id="chips"></div>
      </section>
      <div id="resultArea">
        ${card({
          title: '查询结果', ico: 'sparkles',
          body: emptyState('还没有查询', '在上方输入问题，或从示例里点一个开始', 'chat'),
        })}
      </div>
    </div>

    <div class="stack">
      <section class="card">
        <div class="card-head"><h2><span class="card-title-icon">${icon('activity', 15)}</span>执行过程</h2>
          <span class="text-muted" style="font-size:11px" id="nodeCount">0 个节点</span></div>
        <div class="timeline" id="timeline">
          <div class="tl-desc text-muted">发起查询后，这里会按 LangGraph 节点实时显示执行路径。</div>
        </div>
      </section>

      <section class="card pad-sm">
        <div class="card-head"><h2 style="font-size:13px">当前会话</h2>
          <button class="btn btn-ghost btn-sm" id="newThreadBtn" title="开始新会话">${icon('refresh', 13)} 新建</button></div>
        <dl class="kv">
          <dt>Thread ID</dt><dd id="threadIdText">—</dd>
          <dt>轮数</dt><dd id="turnCount">0</dd>
          <dt>模型模式</dt><dd id="modeText2">—</dd>
        </dl>
        <div class="divider"></div>
        <div style="font-size:11.5px;color:var(--muted);line-height:1.7">
          开启「多轮追问改写」后，可以连续问「那按月呢」「换成品类」，
          系统会把追问补全成独立问题再走检索，避免短追问丢失主题。
        </div>
      </section>

      <section class="card pad-sm">
        <div class="card-head"><h2 style="font-size:13px">链路说明</h2></div>
        <div class="flow-strip" style="flex-direction:column;align-items:stretch;gap:6px">
          <div class="flow-node"><b>01</b> Schema RAG 召回表结构与口径</div>
          <div class="flow-node"><b>02</b> 生成只读 SELECT</div>
          <div class="flow-node"><b>03</b> 条件边校验：不通过直接终止</div>
          <div class="flow-node"><b>04</b> mode=ro 执行 + 汇总引用</div>
        </div>
        <div class="divider"></div>
        <button class="btn btn-danger btn-sm btn-block" id="demoBtn">${icon('shield', 14)} 演示危险 SQL 拦截</button>
      </section>
    </div>
  </div>`;
}

function renderChips(root) {
  const host = qs('#chips', root);
  host.innerHTML = EXAMPLES.map((q) => `<span class="chip" data-q="${escapeHtml(q)}">${escapeHtml(q)}</span>`).join('');
  host.querySelectorAll('[data-q]').forEach((chip) => {
    chip.onclick = () => { qs('#qInput', root).value = chip.dataset.q; ask(); };
  });
}

function setLoading(on) {
  const btn = qs('#askBtn');
  if (!btn) return;
  btn.disabled = on;
  btn.innerHTML = on
    ? `<span class="spinner" style="width:14px;height:14px"></span> 执行中…`
    : `${icon('play', 15)} 查询`;
}

function detailText(detail = {}) {
  const parts = [];
  if (detail.documents != null) parts.push(`召回 ${detail.documents} 条文档`);
  if (detail.tables?.length) parts.push(`表：${detail.tables.join('、')}`);
  if (detail.sql) parts.push(`SQL：${truncate(detail.sql, 70)}`);
  if (detail.valid != null) parts.push(`校验：${detail.valid ? '通过' : '未通过'}`);
  if (detail.reason) parts.push(`原因：${truncate(detail.reason, 50)}`);
  if (detail.row_count != null) parts.push(`返回 ${detail.row_count} 行`);
  if (detail.answer) parts.push(truncate(detail.answer, 60));
  return parts.join(' ｜ ') || '节点已完成';
}

function renderTimeline() {
  const host = qs('#timeline');
  if (!host) return;
  qs('#nodeCount') && (qs('#nodeCount').textContent = `${nodes.length} 个节点`);
  host.innerHTML = nodes.length
    ? nodes.map((n) => timelineItem(n)).join('')
    : `<div class="tl-desc text-muted">发起查询后，这里会按 LangGraph 节点实时显示执行路径。</div>`;
}

function onEvent(ev) {
  if (ev.event === 'start') {
    nodes = [];
    renderTimeline();
    return;
  }
  if (ev.event === 'node') {
    nodes.forEach((n) => { n.state = n.node === 'reject' ? 'blocked' : 'done'; });
    nodes.push({
      node: ev.node,
      state: ev.node === 'reject' ? 'blocked' : 'running',
      title: ev.title || NODE_TITLES[ev.node] || ev.node,
      desc: ev.desc || '',
      detail: detailText(ev.detail),
    });
    renderTimeline();
    return;
  }
  if (ev.event === 'done') {
    nodes.forEach((n) => { n.state = n.node === 'reject' ? 'blocked' : 'done'; });
    renderTimeline();
    renderResult(ev.result);
    return;
  }
  if (ev.event === 'error') {
    toast({ type: 'error', title: '流式执行出错', message: ev.message });
  }
}

function renderResult(r) {
  const area = qs('#resultArea');
  if (!area || !r) return;
  const blocked = r.status !== 'ok';
  const cols = r.columns || [];
  const rows = r.rows || [];
  const chartType = r.chart?.type || 'table';
  const chartHtml = renderChart(r.chart);
  const tableHtml = dataTable(
    cols.map((c) => ({ key: c, label: c })),
    rows,
    { scroll: true, compact: true, emptyTitle: '该查询没有返回数据行' }
  );

  const meta = `
    <div class="meta-line">
      <span><b>参考表：</b>${(r.tables || []).length
        ? (r.tables || []).map((t) => `<span class="pill primary">${escapeHtml(t)}</span>`).join(' ')
        : '无'}</span>
      <span><b>模式：</b>${escapeHtml(r.mode || '—')}</span>
      <span><b>生成器：</b>${escapeHtml(r.generator || '—')}</span>
      <span><b>耗时：</b>${fmtDuration(r.elapsed_ms)}</span>
      ${r.cached ? `<span>${badge('缓存命中', 'purple')}</span>` : ''}
    </div>`;

  const followupNote = r.followup
    ? note(`检测到追问，已补全为「${r.rewritten}」后再进入检索与生成。`, '')
    : '';

  const correctionHtml = (r.attempts || []).length ? `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('refresh', 15)} Agent 自纠轨迹</h2>
        ${badge(`${r.retry_count || 0} 次重写`, r.status === 'ok' ? 'green' : 'red')}</div>
      ${note('校验失败后，条件边把「错误 SQL + 失败原因」回灌生成器重写，再回到 validate 重新校验；安全类错误不会进入此回环。', '')}
      ${dataTable([
        { key: 'round', label: '轮次' },
        { key: 'sql', label: '失败 SQL', render: (a) => `<code class="mono" style="font-size:11px">${escapeHtml(a.sql || '')}</code>` },
        { key: 'reason', label: '失败原因', render: (a) => escapeHtml(a.reason || '') },
        { key: 'revised_to', label: '重写为', render: (a) => `<code class="mono" style="font-size:11px">${escapeHtml(a.revised_to || '')}</code>` },
      ], r.attempts, { compact: true, scroll: true, emptyTitle: '无自纠记录' })}
    </section>` : '';

  const actions = `<div class="row" style="gap:7px">
    <a class="btn btn-sm" href="${api.exportUrl(r.trace_id)}" download>${icon('download', 13)} 导出 CSV</a>
    <button class="btn btn-sm" id="copyAnswerBtn">${icon('copy', 13)} 复制答案</button>
  </div>`;

  area.innerHTML = `
    <section class="card fade-in">
      <div class="card-head">
        <h2><span class="card-title-icon">${icon('sparkles', 15)}</span>查询结果 ${statusBadge(r.status)}</h2>
        ${actions}
      </div>
      <div class="result-head" style="margin-bottom:10px">
        <span class="text-muted" style="font-size:12px">问题：</span>
        <strong style="font-size:13px">${escapeHtml(r.original_question || r.question)}</strong>
      </div>
      <div class="result-answer ${blocked ? 'blocked' : ''}">${escapeHtml(r.answer || '—')}</div>
      ${riskHtml(r.risk)}
      ${followupNote ? `<div style="margin-top:10px">${followupNote}</div>` : ''}
      ${meta}
      ${stepsLine(r.steps)}
    </section>

    <div class="grid cols-2 section-gap">
      <section class="card">
        <div class="card-head"><h2>${icon('chart', 15)} 可视化</h2>${badge(chartTypeName(chartType), 'blue')}</div>
        <div class="chart-box">${chartHtml}</div>
        <div class="text-muted" style="font-size:11px;margin-top:8px">${escapeHtml(r.chart?.reason || '')}</div>
      </section>
      <section class="card">
        <div class="card-head"><h2>${icon('table', 15)} 结果明细</h2>${badge(`${rows.length} 行`, 'gray')}</div>
        ${tableHtml}
      </section>
    </div>

    ${correctionHtml}

    <section class="card section-gap">
      <div class="card-head"><h2>${icon('cpu', 15)} 生成与执行的 SQL</h2>
        ${blocked ? badge(`${r.reason_label || '校验未通过'}`, 'red') : badge('已通过只读校验', 'green')}</div>
      ${codeBlock(r.sql || '—', 'SQL')}
      <div class="divider"></div>
      <div style="font-size:11.5px;color:var(--muted);line-height:1.7">
        校验链路：单语句 / 注释检查 → 仅允许 SELECT → DDL·DML 黑名单 → 表白名单 →
        <span class="inline-code">EXPLAIN</span> 预检 → 强制 LIMIT →
        <span class="inline-code">mode=ro</span> 只读连接 → 聚合口径风险检测。校验不通过时 LangGraph 条件边直接走 reject。
      </div>
    </section>`;

  bindCopyButtons(area);
  const copyBtn = qs('#copyAnswerBtn', area);
  if (copyBtn) copyBtn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(r.answer || '');
      toast({ type: 'success', title: '已复制', message: '答案已复制', timeout: 1800 });
    } catch (e) { toast({ type: 'error', title: '复制失败', message: e.message }); }
  };
  store.set({ lastResult: r, lastQuestion: r.original_question || r.question || '' });
  refreshThreadInfo();
}

/** 聚合口径风险提示：一对多 JOIN 后对「一」方求和会重复计算，这里显式告警。 */
function riskHtml(risk) {
  const warnings = risk?.warnings || [];
  if (!warnings.length) return '';
  const level = risk.level === 'high' ? '高' : risk.level === 'medium' ? '中' : '低';
  const items = warnings.map((w) => `
    <li style="margin-top:5px">${escapeHtml(w.message)}
      ${w.suggestion ? `<div class="text-muted" style="font-size:11.5px">建议：${escapeHtml(w.suggestion)}</div>` : ''}
    </li>`).join('');
  return `
    <div class="card" style="margin-top:10px;padding:12px;background:var(--warning-soft);border-color:var(--warning-border)">
      <div class="row" style="gap:6px;align-items:center">
        ${icon('alert', 14)}<strong style="font-size:12.5px">口径风险（${level}）</strong>
        ${badge(`${warnings.length} 条`, 'amber')}
      </div>
      <ul style="margin:8px 0 0 16px;padding:0;font-size:12px;line-height:1.65">${items}</ul>
    </div>`;
}

function chartTypeName(t) {
  return ({ metric: '指标卡', bar: '柱状图', line: '折线图', pie: '饼图', table: '表格', empty: '空结果' })[t] || t;
}

async function refreshThreadInfo() {
  const tid = store.get('threadId');
  const el = qs('#threadIdText');
  if (el) el.textContent = tid;
  const m = qs('#modeText2');
  if (m) m.textContent = store.get('config')?.settings?.mode || 'offline';
  const c = qs('#turnCount');
  if (!c) return;
  try {
    const d = await api.conversation(tid);
    c.textContent = String(d.turns?.length || 0);
  } catch (_) { c.textContent = '0'; }
}

async function ask(questionText) {
  const input = qs('#qInput');
  const q = String(questionText ?? input?.value ?? '').trim();
  if (!q) { toast({ type: 'warn', title: '请输入问题', message: '问题不能为空' }); return; }
  if (input) input.value = q;
  if (controller) controller.abort();
  setLoading(true);
  qs('#resultArea').innerHTML = `<section class="card"><div class="skeleton" style="height:14px;width:30%"></div>
    <div class="skeleton" style="height:52px;width:100%;margin-top:14px"></div>
    <div class="skeleton" style="height:14px;width:65%;margin-top:14px"></div></section>`;

  const payload = { question: q, show_sql: true, use_cache: store.get('useCache') };
  if (store.get('followupMode')) payload.thread_id = store.get('threadId');

  try {
    if (store.get('useStream')) {
      controller = new AbortController();
      await streamQuery(payload, onEvent, controller.signal);
    } else {
      const r = await api.query(payload);
      onEvent({ event: 'start' });
      (r.steps || []).forEach((s) => onEvent({
        event: 'node', node: s, title: NODE_TITLES[s] || s, desc: '',
        detail: { tables: r.tables, sql: s === 'generate_sql' ? r.sql : '', row_count: r.rows?.length },
      }));
      onEvent({ event: 'done', result: r });
    }
  } catch (e) {
    if (e.name !== 'AbortError') toast({ type: 'error', title: '查询失败', message: e.message });
  } finally {
    controller = null;
    setLoading(false);
  }
}

export async function render(container, params) {
  container.innerHTML = layoutHtml();
  renderChips(container);

  qs('#askBtn', container).onclick = () => ask();
  qs('#qInput', container).addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(); }
  });
  qs('#demoBtn', container).onclick = () => ask(DEMO_QUESTION);
  qs('#newThreadBtn', container).onclick = () => {
    store.newThread();
    nodes = [];
    renderTimeline();
    refreshThreadInfo();
    toast({ type: 'success', title: '已新建会话', message: '追问上下文已清空', timeout: 2000 });
  };

  ['optStream:useStream', 'optCache:useCache', 'optFollowup:followupMode'].forEach((pair) => {
    const [id, key] = pair.split(':');
    const node = qs(`#${id}`, container);
    if (node) node.onchange = () => store.set({ [key]: node.checked });
  });

  await refreshThreadInfo();
  const preset = params?.get('q');
  if (preset) ask(preset);
}
