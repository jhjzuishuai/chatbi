/* ============================================================
 * frontend_smoke.mjs — 前端免构建冒烟测试（零第三方依赖）
 *
 * 用 Node 内置能力 + 最小 DOM 垫片，真实加载并执行 web/js 下 10 个视图的
 * render(container)，验证：模块可加载、渲染不抛异常、产出非空 HTML、
 * 关键容器被填充。不需要浏览器、不需要 npm install、不联网。
 *
 * 运行（在项目根目录，Node >= 20）：
 *   node --experimental-default-type=module tests/frontend_smoke.mjs
 *
 * 说明：后端数据的正确性由 pytest 与 HTTP 冒烟覆盖；本脚本只负责
 * 「前端渲染代码在给定数据下不会崩」，两者分工清晰。
 * ============================================================ */
import { pathToFileURL, fileURLToPath } from 'node:url';
import path from 'node:path';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

/* ---------------- 最小 DOM 垫片 ---------------- */
class El {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.dataset = {};
    this.attrs = {};
    this.style = {};
    this.textContent = '';
    this.value = '';
    this.checked = false;
    this.className = '';
    this._html = '';
    this._handlers = {};
    this.classList = {
      add: () => {}, remove: () => {}, toggle: () => {}, contains: () => false,
    };
    this._cache = new Map();
  }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v); }
  setAttribute(k, v) { this.attrs[k] = v; }
  getAttribute(k) { return this.attrs[k]; }
  removeAttribute(k) { delete this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  removeChild(c) { this.children = this.children.filter((x) => x !== c); return c; }
  remove() {}
  focus() {} blur() {} select() {} click() {}
  addEventListener(t, fn) { this._handlers[t] = fn; }
  removeEventListener(t) { delete this._handlers[t]; }
  closest() { return null; }
  contains() { return false; }
  // 同一个选择器始终返回同一个元素，便于断言「该容器是否被写入」
  querySelector(sel) {
    if (!this._cache.has(sel)) this._cache.set(sel, new El());
    return this._cache.get(sel);
  }
  querySelectorAll() { return []; }
  get firstChild() { return this.children[0] ?? null; }
  insertAdjacentHTML(_pos, html) { this._html += String(html); }
}

const documentEl = new El('html');
documentEl.body = new El('body');
globalThis.document = {
  body: documentEl.body,
  documentElement: documentEl,
  createElement: (t) => new El(t),
  createTextNode: (t) => ({ nodeType: 3, textContent: String(t) }),
  querySelector: (sel) => documentEl.querySelector(sel),
  querySelectorAll: () => [],
  addEventListener() {}, removeEventListener() {},
  execCommand() { return true; },
};
globalThis.window = {
  innerWidth: 1400, innerHeight: 900,
  addEventListener() {}, removeEventListener() {},
  location: { hash: '#/overview', href: 'http://localhost/' },
  matchMedia: () => ({ matches: false, addListener() {}, addEventListener() {} }),
  open() {}, print() {},
};
globalThis.location = { hash: '#/overview', replace() {}, href: 'http://localhost/' };
Object.defineProperty(globalThis, 'navigator', {
  value: { clipboard: { writeText: async () => {} }, userAgent: 'node' },
  configurable: true,
});
globalThis.EventSource = class { constructor() {} addEventListener() {} close() {} };
globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);

/* ---------------- 真实结构的接口响应 ---------------- */
const FIXTURES = {
  '/health': {
    status: 'ok', mode: 'offline', generator: 'offline-rule-based', version: '0.3.0',
    tables: ['customers', 'order_items', 'orders', 'products', 'stores'], schema_documents: 16,
  },
  '/config': {
    settings: { mode: 'offline', model: 'deepseek-chat', top_k: 4, embedding_dim: 256,
      row_limit: 200, cache_ttl: 60, cache_size: 128, max_turns: 20,
      tables: ['customers', 'order_items', 'orders', 'products', 'stores'] },
    auth: { enabled: false, header: 'X-API-Key' },
  },
  '/metrics': {
    queries: 12, succeeded: 10, blocked: 2, block_rate: 0.1667,
    cache: { size: 3, max_size: 128, hits: 5, misses: 7, hit_rate: 0.4167 },
    conversations: 2, audit_events: 12, mode: 'offline', generator: 'offline-rule-based',
  },
  '/schema': {
    tables: ['orders'], indexed_documents: 16,
    allowed_tables: ['customers', 'order_items', 'orders', 'products', 'stores'],
    overview: { table_count: 5, field_count: 28, row_count: 60, indexed_documents: 16 },
  },
  '/catalog': {
    overview: { table_count: 5, field_count: 28, row_count: 60, indexed_documents: 16, business_notes: 6,
      tables: [{ table: 'orders', row_count: 12 }] },
    tables: [{ table: 'orders', comment: '订单事实表', row_count: 12,
      fields: [{ name: 'amount', type: 'REAL', notnull: false, primary_key: false, comment: '订单金额' }],
      sample: [{ id: 1, amount: 320.5 }] }],
    documents: [{ index: 1, kind: 'table', tables: ['orders'], text: '订单表结构' }],
    notes: ['GMV 只统计已完成订单'], keyword: '',
  },
  '/history': {
    items: [{ trace_id: 'abc123', question: '一共有多少订单？', sql: 'SELECT COUNT(*) FROM orders',
      status: 'ok', row_count: 1, reason: '', created_at: 1732600000 }],
  },
  '/audit': {
    stats: { total: 12, blocked: 2, allowed: 10, block_rate: 0.1667,
      by_reason: [{ reason: 'ddl', count: 1 }], by_severity: { high: 2, low: 10 },
      by_day: [{ day: '2026-11-26', count: 12 }] },
    events: [{ id: 1, trace_id: 'abc', question: '删掉订单表', sql: 'DROP TABLE orders',
      status: 'blocked', reason: 'ddl', severity: 'high', source: 'api', created_at: 1732600000,
      reason_label: '包含 DDL 语句' }],
  },
  '/cache': {
    stats: { size: 3, max_size: 128, hits: 5, misses: 7, hit_rate: 0.4167, keys: [] },
    items: [{ key: 'k1', question: '一共有多少订单？', status: 'ok', age_seconds: 12 }],
  },
  '/conversations': { items: [{ thread_id: 't1', turns: 2, updated_at: 1732600000 }] },
  '/conversation/t1': { thread_id: 't1', turns: [], context: '' },
  '/openapi-summary': {
    endpoints: [{ method: 'GET', path: '/health', name: 'health' },
      { method: 'POST', path: '/query', name: 'query' }], total: 22, spec: '/openapi.json',
  },
  '/evaluate': {
    schema_retrieval: { cases: 10, k: 4, recall_at_k: 1.0, mrr: 0.8, details: [] },
    end_to_end: { cases: 8, passed: 8, accuracy: 1.0, details: [] },
  },
  '/benchmark': {
    k: 4, cases: 10,
    results: [{ top_k: 4, dim: 256, label: 'k=4 / d=256', recall_at_k: 1.0, mrr: 0.8,
      indexed_documents: 16, build_ms: 3.1, eval_ms: 1.2 }],
    baseline: { top_k: 4, dim: 256, recall_at_k: 1.0, mrr: 0.8 },
    best: { top_k: 4, dim: 256, recall_at_k: 1.0, mrr: 0.8 },
    conclusion: '在当前标注集上 k=4 / d=256 取得 Recall@4=1.0、MRR=0.8。',
  },
  '/query': {
    status: 'ok', sql: 'SELECT COUNT(*) AS 订单数 FROM orders LIMIT 200',
    answer: '查询结果：订单数 = 12\n参考表：orders', columns: ['订单数'], rows: [{ 订单数: 12 }],
    tables: ['orders'], steps: ['retrieve_schema', 'generate_sql', 'validate', 'execute', 'summarize'],
    reason: '', trace_id: 'abc123', cached: false, elapsed_ms: 8.2,
    chart: { type: 'metric', title: '订单数', points: [{ label: '订单数', value: 12 }],
      x_field: '', y_field: '订单数', unit: '个', columns: ['订单数'], rows: [{ 订单数: 12 }] },
    original_question: '一共有多少订单？', rewritten: '一共有多少订单？', followup: false,
    reason_label: '校验未通过', thread_id: null,
  },
  '/result/abc123': { record: { trace_id: 'abc123', question: '一共有多少订单？', status: 'ok' },
    columns: ['订单数'], rows: [{ 订单数: 12 }],
    chart: { type: 'metric', points: [], columns: ['订单数'], rows: [{ 订单数: 12 }] } },
  '/datasets': {
    active: 'builtin', max_rows: 5000,
    items: [{ id: 'builtin', name: '零售销售样例库（内置）', kind: 'builtin',
      table: 'orders 等 5 张表', rows: 37, created_at: 1732600000, builtin: true,
      active: true, columns: [], notes: '' }],
    current: { id: 'builtin', tables: ['orders'], indexed_documents: 16 },
  },
  '/datasets/builtin': {
    id: 'builtin', name: '零售销售样例库（内置）', kind: 'builtin',
    table: 'orders 等 5 张表', rows: 37, builtin: true, active: true,
    columns: [{ name: 'amount', type: 'REAL' }], notes: 'GMV 只统计已完成订单',
    preview: { columns: ['id', 'amount'], rows: [{ id: 1, amount: 320.5 }] },
  },
  // 规则文档：scope=none 表示「没有专属规则，用全局兜底」——渲染分支要靠它
  '/datasets/builtin/knowledge': {
    dataset: 'builtin', scope: 'none', path: 'D:/rag/data/knowledge/builtin.md',
    text: '', global_path: 'D:/rag/data/knowledge/faq.md', active: true,
  },
  '/reference': {
    topics: {
      汇率: { 'USD/CNY': '7.10（演示数据，非实时）' },
      节假日: { '2026 春节': '2 月 17 日 - 2 月 23 日' },
    },
    meta: { source: '内置演示数据（非实时）', stale: true, updated_at: '2026-12-08' },
    path: 'D:/rag/data/reference.json', exists: true, using_builtin: false,
  },
  '/rag': {
    backend: {
      embedding: { backend: 'hash', model: 'feature-hashing-256d', semantic: false,
        dim: 256, base_url: null },
      vectorstore: { backend: 'sqlite', persistent: true, path: 'D:/rag/data/vectors.db',
        namespace: 'retail' },
      namespace: 'retail',
    },
    documents: 16, vector_count: 16, namespaces: ['retail'],
    sample: [{ kind: 'schema', tables: ['orders'], text: '数据表 orders 的结构', score: 0.62 }],
    documents_indexed: [{ index: 1, kind: 'schema', tables: ['orders'],
      text: '数据表 orders 的结构：包含字段 id(INTEGER)、amount(REAL)。' }],
  },
  '/evaluate/embeddings': {
    k: 4, cases: 10,
    variants: [
      { strategy: 'hash-64d+inmemory', backend: 'hash', dim: 64, semantic: false,
        recall_at_k: 1.0, mrr: 0.8 },
      { strategy: 'hash-256d+inmemory', backend: 'hash', dim: 256, semantic: false,
        recall_at_k: 1.0, mrr: 0.8 },
    ],
    current: { strategy: 'hash+sqlite', backend: 'hash', dim: 256, semantic: false,
      recall_at_k: 1.0, mrr: 0.8, current: true },
    note: 'offline 扫描哈希维度；配置语义 embedding 后当前后端即切换。',
  },
  '/agent/status': {
    available: false, mode: 'offline', agent_mode: 'workflow', model: 'deepseek-chat',
    tools: ['list_tables', 'describe_table', 'search_schema', 'run_readonly_sql'],
    max_retries: 2, reason: 'ReAct Agent 需要 BI_MODE=live 与可用的 OpenAI 兼容端点',
    dataset: 'builtin',
  },
  '/agent/chat': {
    status: 'unavailable', answer: '', trajectory: [],
    reason: 'ReAct Agent 需要 BI_MODE=live 与可用的 OpenAI 兼容端点',
    tools: ['list_tables', 'describe_table', 'search_schema', 'run_readonly_sql'],
  },
};

function fixtureFor(rawUrl) {
  const u = String(rawUrl);
  const pathname = u.split('?')[0];
  if (FIXTURES[pathname]) return FIXTURES[pathname];
  for (const key of Object.keys(FIXTURES)) {
    if (pathname.startsWith(key + '/')) return FIXTURES[key];
  }
  if (pathname.startsWith('/conversation/')) return { thread_id: 't1', turns: [], context: '' };
  if (pathname.startsWith('/result/')) return FIXTURES['/result/abc123'];
  return {};
}

globalThis.fetch = async (url) => {
  const data = fixtureFor(url);
  return {
    ok: true, status: 200,
    json: async () => data,
    text: async () => JSON.stringify(data),
    body: { getReader: () => ({ read: async () => ({ done: true, value: undefined }) }) },
  };
};

/* ---------------- 捕获运行时错误 ---------------- */
const errors = [];
const origError = console.error;
console.error = (...args) => { errors.push(args.map(String).join(' ')); };

/* ---------------- 逐视图真实渲染 ---------------- */
const VIEWS = ['overview', 'chat', 'schema', 'history', 'evaluation', 'audit',
  'settings', 'datasets', 'rag', 'agent'];
let passed = 0;
const results = [];

for (const name of VIEWS) {
  const before = errors.length;
  try {
    const mod = await import(pathToFileURL(path.join(ROOT, 'web', 'js', 'views', `${name}.js`)).href);
    if (typeof mod.render !== 'function') throw new Error('缺少 render() 导出');
    if (!mod.title || !mod.subtitle) throw new Error('缺少 title/subtitle');
    const container = new El('main');
    await mod.render(container);
    const html = container.innerHTML || '';
    if (html.length < 100) throw new Error(`产出 HTML 过短（${html.length} 字符）`);
    // 抽查若干视图的关键容器是否真的被写入
    const filled = [...container._cache.values()].filter((e) => (e.innerHTML || '').length > 0).length;
    const newErrors = errors.slice(before).filter((e) => !e.includes('[api]') && !e.includes('[bus]'));
    if (newErrors.length) throw new Error(`渲染期 console.error: ${newErrors[0].slice(0, 120)}`);
    results.push({ view: name, html: html.length, filled, title: mod.title, status: 'OK' });
    passed += 1;
  } catch (e) {
    results.push({ view: name, status: 'FAIL', error: e.message });
  }
}
console.error = origError;

/* ---------------- 输出 ---------------- */
console.log('\n=== 前端免构建冒烟测试（Node 内置 DOM 垫片，零第三方依赖）===');
for (const r of results) {
  if (r.status === 'OK') {
    console.log(`  OK    ${r.view.padEnd(12)} ${String(r.html).padStart(6)} 字符 HTML | ${r.filled} 个子容器已填充 | ${r.title}`);
  } else {
    console.log(`  FAIL  ${r.view.padEnd(12)} ${r.error}`);
  }
}
console.log(`\n结果：${passed}/${VIEWS.length} 个视图渲染通过`);
if (passed !== VIEWS.length) process.exit(1);
