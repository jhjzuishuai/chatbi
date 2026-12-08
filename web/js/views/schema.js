/* ============================================================
   views/schema.js — 数据字典
   ============================================================ */
import { qs, escapeHtml, icon, debounce } from '../core.js';
import { api, safe } from '../api.js';
import { card, badge, sectionTitle, emptyState, note } from '../components.js';

export const title = '数据字典';
export const subtitle = '表结构、字段口径与 Schema RAG 索引内容';

let activeTab = 'tables';
let cacheData = null;

function tabsHtml() {
  const items = [['tables', '表结构'], ['documents', '索引文档'], ['notes', '业务口径']];
  return `<div class="tabs" id="schemaTabs">${items.map(([k, label]) =>
    `<button class="tab ${activeTab === k ? 'active' : ''}" data-tab="${k}">${label}</button>`
  ).join('')}</div>`;
}

function tableCard(t) {
  const fields = (t.fields || []).map((f) => `<div class="field-row">
    <div class="fname">${escapeHtml(f.name)}${f.primary_key ? '<span class="pk">PK</span>' : ''}</div>
    <div class="ftype">${escapeHtml(f.type)}</div>
    <div class="fcomment">${escapeHtml(f.comment || '—')}</div>
  </div>`).join('');

  const sample = (t.sample || []);
  const sampleHtml = sample.length
    ? `<details style="padding:9px 15px"><summary style="cursor:pointer;font-size:11.5px;color:var(--primary)">查看样例数据（${sample.length} 行）</summary>
        <div class="table-wrap" style="margin-top:9px"><table class="data compact"><thead><tr>
        ${(t.fields || []).map((f) => `<th>${escapeHtml(f.name)}</th>`).join('')}</tr></thead><tbody>
        ${sample.map((r) => `<tr>${(t.fields || []).map((f) => `<td>${escapeHtml(String(r[f.name] ?? '—'))}</td>`).join('')}</tr>`).join('')}
        </tbody></table></div></details>`
    : '';

  return `<div class="schema-table-card">
    <div class="schema-table-head">
      ${icon('table', 15)}
      <span class="st-name">${escapeHtml(t.table)}</span>
      ${badge(`${t.row_count} 行`, 'blue')}
      <span class="st-count">${(t.fields || []).length} 个字段</span>
    </div>
    <div class="schema-comment">${escapeHtml(t.comment || '—')}</div>
    ${fields}
    ${sampleHtml}
  </div>`;
}

function bodyHtml(data) {
  if (activeTab === 'documents') {
    const docs = data.documents || [];
    return `<div class="stack" style="gap:0">${docs.length ? docs.map((d) => `<div class="doc-item">
      <div class="doc-head">
        <span class="pill">#${d.index}</span>
        ${badge(d.kind === 'schema' ? '表结构' : '业务口径', d.kind === 'schema' ? 'blue' : 'teal')}
        ${(d.tables || []).map((t) => `<span class="pill primary">${escapeHtml(t)}</span>`).join('')}
      </div>
      <div class="doc-text">${escapeHtml(d.text)}</div>
    </div>`).join('') : emptyState('暂无索引文档')}</div>`;
  }
  if (activeTab === 'notes') {
    const notes = data.notes || [];
    return `<div>${notes.length ? notes.map((n) => `<div class="note-item">${escapeHtml(n)}</div>`).join('')
      : emptyState('暂无业务口径文档')}</div>
      <div style="margin-top:14px">${note('业务口径会与表结构一起被索引。问「客单价怎么算」「GMV 包含哪些订单」时，检索命中口径文档，生成的 SQL 才不会算错。', '')}</div>`;
  }
  const tables = data.tables || [];
  return `<div class="stack">${tables.length ? tables.map(tableCard).join('')
    : emptyState('没有匹配的表', '换个关键词试试', 'search')}</div>`;
}

function overviewHtml(data) {
  const o = data.overview || {};
  return `<div class="grid cols-4">
    ${[['数据表', o.table_count ?? 0, 'database', 'blue'], ['字段', o.field_count ?? 0, 'layers', 'teal'],
       ['样例数据行', o.row_count ?? 0, 'table', 'purple'], ['索引文档', o.indexed_documents ?? 0, 'book', 'amber']]
      .map(([label, value, ico, tint]) => `<div class="stat-card">
        <div class="stat-ico tint-${tint}">${icon(ico, 17)}</div>
        <div class="label">${label}</div><div class="value">${value}</div></div>`).join('')}
  </div>`;
}

export async function render(container) {
  container.innerHTML = `
    <section class="card">
      <div class="card-head"><h2>${icon('database', 15)} 元数据概览</h2>
        <span class="text-muted" style="font-size:11px">只读分析库 · 固定样例数据</span></div>
      <div class="row" style="gap:9px">
        <input class="input" id="schemaSearch" placeholder="搜索表名或字段，例如 amount、category、订单" autocomplete="off">
        <button class="btn" id="schemaReset">重置</button>
      </div>
      <div id="overviewBox" style="margin-top:16px"></div>
    </section>
    <div class="section-gap">${tabsHtml()}</div>
    <div id="schemaBody"><div class="card"><div class="skeleton" style="height:180px"></div></div></div>`;

  const load = async (keyword = '') => {
    qs('#schemaBody', container).innerHTML = `<div class="card"><div class="skeleton" style="height:180px"></div></div>`;
    const data = await safe(() => api.catalog(keyword), null);
    if (!data) return;
    cacheData = data;
    qs('#overviewBox', container).innerHTML = overviewHtml(data);
    qs('#schemaTabs', container).innerHTML = ['tables', 'documents', 'notes'].map((k, i) => {
      const labels = { tables: '表结构', documents: '索引文档', notes: '业务口径' };
      return `<button class="tab ${activeTab === k ? 'active' : ''}" data-tab="${k}">${labels[k]}</button>`;
    }).join('');
    bindTabs();
    qs('#schemaBody', container).innerHTML = bodyHtml(data);
  };

  const bindTabs = () => {
    qs('#schemaTabs', container)?.querySelectorAll('[data-tab]').forEach((btn) => {
      btn.onclick = () => {
        activeTab = btn.dataset.tab;
        qs('#schemaTabs', container).innerHTML = ['tables', 'documents', 'notes'].map((k) => {
          const labels = { tables: '表结构', documents: '索引文档', notes: '业务口径' };
          return `<button class="tab ${activeTab === k ? 'active' : ''}" data-tab="${k}">${labels[k]}</button>`;
        }).join('');
        bindTabs();
        if (cacheData) qs('#schemaBody', container).innerHTML = bodyHtml(cacheData);
      };
    });
  };

  const search = qs('#schemaSearch', container);
  search.addEventListener('input', debounce(() => load(search.value.trim()), 260));
  qs('#schemaReset', container).onclick = () => { search.value = ''; load(''); };
  await load('');
}
