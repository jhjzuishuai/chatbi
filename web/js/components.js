/* ============================================================
   components.js — 可复用 UI 组件（返回 HTML 字符串或直接操作 DOM）
   ============================================================ */
import { escapeHtml, icon, fmtNum, fmtTime, truncate, bus } from './core.js';

export function statCard({ label, value, hint = '', ico = 'chart', tint = 'blue', suffix = '' }) {
  return `<div class="stat-card">
    <div class="stat-ico tint-${tint}">${icon(ico, 17)}</div>
    <div class="label">${escapeHtml(label)}</div>
    <div class="value">${escapeHtml(String(value))}${suffix ? `<small>${escapeHtml(suffix)}</small>` : ''}</div>
    ${hint ? `<div class="hint">${escapeHtml(hint)}</div>` : ''}
  </div>`;
}

export function card({ title = '', subtitle = '', body = '', extra = '', cls = '', ico = '' }) {
  const head = title
    ? `<div class="card-head"><div><h2>${ico ? `<span class="card-title-icon">${icon(ico, 15)}</span>` : ''}${escapeHtml(title)}</h2>${subtitle ? `<div class="sub">${escapeHtml(subtitle)}</div>` : ''}</div>${extra ? `<div>${extra}</div>` : ''}</div>`
    : '';
  return `<section class="card ${cls}">${head}${body}</section>`;
}

export function badge(text, tone = 'gray', dot = false) {
  return `<span class="badge badge-${tone} ${dot ? 'badge-dot' : ''}">${escapeHtml(String(text))}</span>`;
}

export function statusBadge(status) {
  return status === 'ok' ? badge('已执行', 'green', true) : badge('已拦截', 'red', true);
}

/**
 * 通用数据表。
 * columns: [{key, label, render(row)->html, align, cls}]
 */
export function dataTable(columns, rows, opts = {}) {
  if (!rows || !rows.length) return emptyState(opts.emptyTitle || '暂无记录', opts.emptyDesc || '数据会在产生查询后显示');
  const head = columns.map((c) => `<th${c.align === 'right' ? ' style="text-align:right"' : ''}>${escapeHtml(c.label)}</th>`).join('');
  const body = rows.map((row, i) => `<tr${opts.rowAttr?.(row) || ''}>` + columns.map((c) => {
    // 自定义 render 负责自己的转义；普通列一律转义后再截断
    const content = c.render
      ? (c.render(row, i) ?? '')
      : escapeHtml(truncate(String(row[c.key] ?? ''), c.max || 200));
    const cls = `${c.cls || ''}${c.align === 'right' ? ' num' : ''}`;
    return `<td class="${cls}">${content}</td>`;
  }).join('') + '</tr>').join('');
  return `<div class="table-wrap ${opts.scroll ? 'table-scroll' : ''}">
    <table class="data ${opts.compact ? 'compact' : ''}"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>
  </div>`;
}

const SQL_KEYWORDS = /\b(SELECT|FROM|WHERE|GROUP|BY|ORDER|HAVING|JOIN|ON|AS|LIMIT|OFFSET|AND|OR|NOT|IN|LIKE|BETWEEN|IS|NULL|DESC|ASC|INNER|LEFT|RIGHT|OUTER|WITH|UNION|ALL|CASE|WHEN|THEN|ELSE|END|DISTINCT|EXPLAIN|QUERY|PLAN|INSERT|UPDATE|DELETE|DROP|CREATE|TABLE|PRAGMA|SET)\b/i;
const SQL_FUNCS = /\b(ROUND|SUM|AVG|COUNT|MIN|MAX|SUBSTR|COALESCE|IFNULL|CAST|ABS|LENGTH|UPPER|LOWER|DATE)\b/i;

/** SQL 语法高亮：对原文做 token 扫描，逐段转义后上色，既安全又不破坏字符串字面量 */
export function sqlHighlight(sql) {
  const src = String(sql || '—');
  const token = /('(?:[^']|'')*')|(--[^\n]*|\/\*[\s\S]*?\*\/)|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_][A-Za-z0-9_]*\b)/g;
  let out = '', last = 0, m;
  while ((m = token.exec(src)) !== null) {
    out += escapeHtml(src.slice(last, m.index));
    const [match, str, comment, num, word] = m;
    if (str) out += `<span class="sql-str">${escapeHtml(str)}</span>`;
    else if (comment) out += `<span class="sql-comment">${escapeHtml(comment)}</span>`;
    else if (num) out += `<span class="sql-num">${num}</span>`;
    else if (word && SQL_FUNCS.test(word)) out += `<span class="sql-fn">${escapeHtml(word)}</span>`;
    else if (word && SQL_KEYWORDS.test(word)) out += `<span class="sql-kw">${escapeHtml(word)}</span>`;
    else out += escapeHtml(match);
    last = m.index + match.length;
  }
  return out + escapeHtml(src.slice(last));
}

export function codeBlock(sql, headText = '生成的 SQL') {
  return `<div class="code-head"><span>${escapeHtml(headText)}</span>
    <button class="link-btn" data-copy-sql="${escapeHtml(sql || '')}">复制</button></div>
    <pre class="code-block">${sqlHighlight(sql)}</pre>`;
}

export function stepsLine(steps) {
  const list = steps || [];
  return `<div class="steps-line">${list.map((s, i) =>
    `${i ? '<span class="step-arrow">→</span>' : ''}<span class="step-pill ${s === 'reject' ? 'reject' : ''}">${escapeHtml(s)}</span>`
  ).join('')}</div>`;
}

export function emptyState(title, desc = '', ico = 'table') {
  return `<div class="empty">${icon(ico, 38)}
    <div class="empty-title">${escapeHtml(title)}</div>
    ${desc ? `<div class="empty-desc">${escapeHtml(desc)}</div>` : ''}
  </div>`;
}

export function skeletonCards(n = 4) {
  return `<div class="grid cols-4">${Array.from({ length: n }, () =>
    `<div class="card"><div class="skeleton" style="height:12px;width:45%"></div>
      <div class="skeleton" style="height:28px;width:65%;margin-top:12px"></div>
      <div class="skeleton" style="height:10px;width:80%;margin-top:10px"></div></div>`
  ).join('')}</div>`;
}

export function sectionTitle(text, desc = '') {
  return `<div style="margin:20px 0 12px"><h2 style="font-size:15px;font-weight:700">${escapeHtml(text)}</h2>
    ${desc ? `<div style="font-size:11.5px;color:var(--muted);margin-top:2px">${escapeHtml(desc)}</div>` : ''}</div>`;
}

export function note(text, tone = '') {
  return `<div class="note ${tone}">${escapeHtml(text)}</div>`;
}

/* ---------------- 交互式组件 ---------------- */
export function toast({ type = 'info', title = '提示', message = '', timeout = 3600 }) {
  const host = document.querySelector('#toastHost');
  if (!host) return;
  const node = document.createElement('div');
  node.className = `toast ${type}`;
  node.innerHTML = `<div style="flex:1"><div class="toast-title">${escapeHtml(title)}</div>
    ${message ? `<div class="toast-msg">${escapeHtml(message)}</div>` : ''}</div>
    <button class="modal-close" aria-label="关闭">×</button>`;
  node.querySelector('button').onclick = () => node.remove();
  host.appendChild(node);
  setTimeout(() => { node.style.opacity = '0'; node.style.transition = 'opacity .25s'; setTimeout(() => node.remove(), 260); }, timeout);
}

export function modal({ title = '详情', body = '', width = '' }) {
  const host = document.querySelector('#modalHost');
  if (!host) return;
  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML = `<div class="modal" ${width ? `style="width:${width}"` : ''}>
    <div class="modal-head"><h3>${escapeHtml(title)}</h3><button class="modal-close" aria-label="关闭">×</button></div>
    <div class="modal-body">${body}</div>
  </div>`;
  const close = () => mask.remove();
  mask.querySelector('.modal-close').onclick = close;
  mask.addEventListener('click', (e) => { if (e.target === mask) close(); });
  const onKey = (e) => { if (e.key === 'Escape') { close(); document.removeEventListener('keydown', onKey); } };
  document.addEventListener('keydown', onKey);
  host.appendChild(mask);
  return mask;
}

/** 绑定所有 [data-copy-sql] 的复制行为（在视图渲染后调用一次） */
export function bindCopyButtons(root = document) {
  root.querySelectorAll('[data-copy-sql]').forEach((btn) => {
    btn.onclick = async () => {
      const text = btn.getAttribute('data-copy-sql') || '';
      try {
        await navigator.clipboard.writeText(text);
        toast({ type: 'success', title: '已复制', message: 'SQL 已复制到剪贴板', timeout: 1800 });
      } catch (e) { toast({ type: 'error', title: '复制失败', message: e.message }); }
    };
  });
}

/** 生成时间线节点 HTML */
export function timelineItem({ state = 'pending', title, desc = '', detail = '' }) {
  const mark = state === 'done' ? icon('check', 10) : state === 'blocked' ? icon('x', 10) : '';
  return `<div class="tl-item ${state}">
    <div class="tl-dot">${mark}</div>
    <div class="tl-body">
      <div class="tl-title">${escapeHtml(title)}</div>
      ${desc ? `<div class="tl-desc">${escapeHtml(desc)}</div>` : ''}
      ${detail ? `<div class="tl-detail">${escapeHtml(detail)}</div>` : ''}
    </div>
  </div>`;
}

bus.on('toast', toast);
