/* ============================================================
   views/rag.js — RAG 后端：embedding / 向量库 / 索引文档 / 对比评测
   ============================================================ */
import { qs, escapeHtml, icon, fmtPct } from '../core.js';
import { api, safe } from '../api.js';
import { badge, note, toast, dataTable, emptyState } from '../components.js';

export const title = 'RAG 后端';
export const subtitle = '可切换 embedding、持久化向量库与召回质量评测';

let state = { rag: null, compare: null };

function kv(rows) {
  return `<dl class="kv" style="grid-template-columns:120px 1fr">${
    rows.map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${v}</dd>`).join('')
  }</dl>`;
}

function backendHtml() {
  const b = state.rag?.backend || {};
  const emb = b.embedding || {};
  const vs = b.vectorstore || {};
  return `
    <div class="grid cols-2">
      <section class="card">
        <div class="card-head"><h2>${icon('cpu', 15)} Embedding</h2>
          ${badge(emb.semantic ? '语义向量' : '哈希向量', emb.semantic ? 'green' : 'amber')}</div>
        ${kv([
          ['后端', escapeHtml(emb.backend || '—')],
          ['模型', `<span class="mono">${escapeHtml(emb.model || '—')}</span>`],
          ['维度', escapeHtml(String(emb.dim ?? '—'))],
          ['语义泛化', emb.semantic ? badge('支持', 'green') : badge('不支持（同义词弱）', 'amber')],
          ['端点', `<span class="mono">${escapeHtml(emb.base_url || '本地计算')}</span>`],
          ['批量上限', emb.batch_size
            ? `${escapeHtml(String(emb.batch_size))} 条/请求（自动分批，适配百炼限制）`
            : '不适用（本地哈希无批量请求）'],
        ])}
      </section>
      <section class="card">
        <div class="card-head"><h2>${icon('layers', 15)} 向量库</h2>
          ${badge(vs.persistent ? '持久化' : '内存', vs.persistent ? 'green' : 'gray')}</div>
        ${kv([
          ['后端', escapeHtml(vs.backend || '—')],
          ['namespace', `<span class="mono">${escapeHtml(b.namespace || '—')}</span>`],
          ['存储路径', `<span class="mono" style="font-size:11px">${escapeHtml(vs.path || '进程内存')}</span>`],
          ['本库向量数', escapeHtml(String(state.rag?.vector_count ?? '—'))],
          ['已存 namespace', (state.rag?.namespaces || []).map((n) => `<span class="pill">${escapeHtml(n)}</span>`).join(' ') || '—'],
          ['索引文档数', escapeHtml(String(state.rag?.documents ?? '—'))],
        ])}
      </section>
    </div>`;
}

function sampleHtml() {
  const rows = state.rag?.sample || [];
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('search', 15)} 一次真实召回</h2>
        <span class="text-muted" style="font-size:11px">问题「订单金额」· 带余弦分数</span></div>
      ${rows.length ? dataTable([
        { key: 'rank', label: '#', render: (_, i) => String(i + 1) },
        { key: 'kind', label: '类型', render: (r) => badge(r.kind === 'schema' ? '表结构' : '业务口径', r.kind === 'schema' ? 'blue' : 'purple') },
        { key: 'tables', label: '关联表', render: (r) => (r.tables || []).map((t) => `<span class="pill primary">${escapeHtml(t)}</span>`).join(' ') || '—' },
        { key: 'score', label: '余弦分', render: (r) => r.score == null ? '—' : `<span class="mono">${escapeHtml(String(r.score))}</span>` },
        { key: 'text', label: '命中内容', render: (r) => `<span title="${escapeHtml(r.text || '')}">${escapeHtml((r.text || '').slice(0, 90))}…</span>` },
      ], rows, { compact: true }) : emptyState('暂无召回数据', '服务返回为空')}
    </section>`;
}

function docsHtml() {
  const rows = state.rag?.documents_indexed || [];
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('book', 15)} 索引了什么</h2>
        ${badge(`${rows.length} 条`, 'gray')}</div>
      ${note('只索引表结构与业务口径，不索引业务数据行：索引大小与数据量无关，也不会把业务数据暴露给向量库。', '')}
      ${rows.length ? dataTable([
        { key: 'index', label: '#' },
        { key: 'kind', label: '类型', render: (r) => badge(r.kind === 'schema' ? 'schema' : 'business', r.kind === 'schema' ? 'blue' : 'purple') },
        { key: 'tables', label: '表', render: (r) => (r.tables || []).map((t) => `<span class="pill">${escapeHtml(t)}</span>`).join(' ') },
        { key: 'text', label: '文本', render: (r) => escapeHtml((r.text || '').slice(0, 110)) },
      ], rows, { compact: true, scroll: true, emptyTitle: '暂无索引文档' }) : emptyState('暂无索引文档', '')}
    </section>`;
}

function compareHtml() {
  const c = state.compare;
  if (!c) return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('chart', 15)} Embedding 策略对比</h2>
        <button class="btn btn-sm btn-primary" id="ragCompareBtn">${icon('play', 13)} 运行对比评测</button></div>
      ${note('扫描 64/128/256/512 维哈希向量与当前生产后端，在同一批 10 条标注集上计算 Recall@k 与 MRR。点击运行产出真实数字。', '')}
    </section>`;
  const rows = [...(c.variants || []), c.current].filter(Boolean);
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('chart', 15)} Embedding 策略对比</h2>
        <button class="btn btn-sm" id="ragCompareBtn">${icon('refresh', 13)} 重新运行</button></div>
      ${dataTable([
        { key: 'strategy', label: '策略', render: (r) => `<span class="mono">${escapeHtml(r.strategy)}</span>${r.current ? ' ' + badge('当前', 'green') : ''}` },
        { key: 'backend', label: '后端' },
        { key: 'semantic', label: '语义', render: (r) => r.semantic ? badge('是', 'green') : badge('否', 'gray') },
        { key: 'recall_at_k', label: `Recall@${c.k}`, render: (r) => `<b>${fmtPct(r.recall_at_k * 100, 0)}</b>` },
        { key: 'mrr', label: 'MRR', render: (r) => `<span class="mono">${escapeHtml(String(r.mrr))}</span>` },
      ], rows, { compact: true })}
      <div style="margin-top:10px">${note(escapeHtml(c.note || ''), '')}</div>
    </section>`;
}

function switchHtml() {
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('settings', 15)} 切换到生产级 RAG</h2></div>
      <div class="code-block mono" style="white-space:pre-wrap;font-size:12px;line-height:1.7"># 语义 embedding（阿里云百炼）
BI_EMBEDDING_BACKEND=openai
BI_EMBEDDING_MODEL=text-embedding-v3
BI_EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
BI_EMBEDDING_API_KEY=sk-xxx

# 或本地 Ollama（零费用）
BI_EMBEDDING_BASE_URL=http://localhost:11434/v1
BI_EMBEDDING_MODEL=bge-m3

# 向量库后端：sqlite（默认，持久化） / memory（LangChain 内存版）
BI_VECTOR_BACKEND=sqlite</div>
      ${note('Embeddings 与 VectorStore 都是 LangChain 标准接口，切换只改 build_schema_store() 一处装配；检索、评测、图编排代码一行都不用动。要上 Chroma/Milvus，替换的也是这一处。', '')}
    </section>`;
}

async function paint(container) {
  state.rag = await safe(() => api.rag(), null);
  container.innerHTML = backendHtml() + sampleHtml() + docsHtml() + compareHtml() + switchHtml();
  const btn = qs('#ragCompareBtn', container);
  if (btn) btn.onclick = async () => {
    btn.disabled = true;
    const r = await safe(() => api.evaluateEmbeddings(4), null);
    btn.disabled = false;
    if (!r) return;
    state.compare = r;
    toast({ type: 'success', title: '对比完成', message: `${r.variants.length + 1} 组策略 · ${r.cases} 条标注` });
    container.innerHTML = backendHtml() + sampleHtml() + docsHtml() + compareHtml() + switchHtml();
    const again = qs('#ragCompareBtn', container);
    if (again) again.onclick = btn.onclick;
  };
}

export async function render(container) {
  container.innerHTML = `<div class="skeleton" style="height:320px"></div>`;
  state.compare = null;
  await paint(container);
}
