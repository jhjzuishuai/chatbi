/* ============================================================
   charts.js — 原生 SVG 图表（不引第三方库，断网可渲染）
   所有函数返回 SVG 字符串，由视图插入 .chart-box 容器
   ============================================================ */
import { escapeHtml, fmtNum, truncate } from './core.js';

export const COLORS = ['#2563eb', '#0d9488', '#7c3aed', '#e08a1e', '#d94f70', '#3d8b5f', '#5b6ee1', '#8a94a6'];
const TEXT = '#475569';
const MUTED = '#8693a7';
const GRID = '#e9edf3';

function niceMax(v) {
  if (v <= 0) return 1;
  const exp = Math.floor(Math.log10(v));
  const base = 10 ** exp;
  const n = v / base;
  const step = n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10;
  return step * base;
}

function ticks(max, count = 4) {
  return Array.from({ length: count + 1 }, (_, i) => (max / count) * i);
}

function axisLabel(text) {
  return `<text fill="${MUTED}" font-size="10" font-family="sans-serif">${escapeHtml(text)}</text>`;
}

/** 竖向柱状图；类别过多时自动切换为横向，避免标签重叠。 */
export function barChart(points, opts = {}) {
  const list = (points || []).filter((p) => p && Number.isFinite(Number(p.value)));
  if (!list.length) return emptyChart('暂无可绘制的数据');
  if (list.length > 6) return hbarChart(list, opts);
  const W = 620, H = 240, pad = { l: 52, r: 16, t: 14, b: 42 };
  const max = niceMax(Math.max(...list.map((p) => Number(p.value))));
  const innerW = W - pad.l - pad.r, innerH = H - pad.t - pad.b;
  const slot = innerW / list.length;
  const bw = Math.min(52, slot * 0.56);
  let out = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="柱状图">`;
  ticks(max).forEach((t, i) => {
    const y = pad.t + innerH - (t / max) * innerH;
    out += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="${GRID}" stroke-width="1" ${i === 0 ? '' : 'stroke-dasharray="3 3"'} />`;
    out += `<text x="${pad.l - 8}" y="${y + 3.5}" text-anchor="end" fill="${MUTED}" font-size="10">${fmtNum(t, 0)}</text>`;
  });
  list.forEach((p, i) => {
    const v = Number(p.value);
    const h = Math.max(2, (v / max) * innerH);
    const x = pad.l + slot * i + (slot - bw) / 2;
    const y = pad.t + innerH - h;
    const color = COLORS[i % COLORS.length];
    out += `<rect x="${x}" y="${y}" width="${bw}" height="${h}" rx="4" fill="${color}" opacity=".88"><title>${escapeHtml(p.label)}: ${fmtNum(v)}</title></rect>`;
    out += `<text x="${x + bw / 2}" y="${y - 6}" text-anchor="middle" fill="${TEXT}" font-size="10.5" font-weight="600">${fmtNum(v, v % 1 === 0 ? 0 : 1)}</text>`;
    out += `<text x="${pad.l + slot * i + slot / 2}" y="${H - 20}" text-anchor="middle" fill="${MUTED}" font-size="10.5">${escapeHtml(truncate(p.label, 8))}</text>`;
  });
  return out + '</svg>';
}

/** 横向柱状图 */
export function hbarChart(points, opts = {}) {
  const list = (points || []).filter((p) => p && Number.isFinite(Number(p.value)));
  if (!list.length) return emptyChart('暂无可绘制的数据');
  const rowH = 30, W = 620, labelW = 118, pad = { l: labelW, r: 58, t: 10, b: 8 };
  const H = pad.t + pad.b + list.length * rowH;
  const innerW = W - pad.l - pad.r;
  const max = niceMax(Math.max(...list.map((p) => Number(p.value))));
  let out = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="横向柱状图">`;
  list.forEach((p, i) => {
    const v = Number(p.value);
    const y = pad.t + i * rowH;
    const w = Math.max(2, (v / max) * innerW);
    const color = COLORS[i % COLORS.length];
    out += `<text x="${pad.l - 9}" y="${y + 19}" text-anchor="end" fill="${TEXT}" font-size="11">${escapeHtml(truncate(p.label, 10))}</text>`;
    out += `<rect x="${pad.l}" y="${y + 6}" width="${innerW}" height="16" rx="4" fill="#f0f2f6" />`;
    out += `<rect x="${pad.l}" y="${y + 6}" width="${w}" height="16" rx="4" fill="${color}" opacity=".88"><title>${escapeHtml(p.label)}: ${fmtNum(v)}</title></rect>`;
    out += `<text x="${pad.l + w + 7}" y="${y + 19}" fill="${TEXT}" font-size="10.5" font-weight="600">${fmtNum(v, v % 1 === 0 ? 0 : 1)}</text>`;
  });
  return out + '</svg>';
}

/** 折线图（带面积渐变） */
export function lineChart(points, opts = {}) {
  const list = (points || []).filter((p) => p && Number.isFinite(Number(p.value)));
  if (!list.length) return emptyChart('暂无可绘制的数据');
  const W = 620, H = 240, pad = { l: 52, r: 18, t: 16, b: 40 };
  const innerW = W - pad.l - pad.r, innerH = H - pad.t - pad.b;
  const max = niceMax(Math.max(...list.map((p) => Number(p.value))));
  const step = list.length > 1 ? innerW / (list.length - 1) : 0;
  const xy = list.map((p, i) => ({
    x: pad.l + (list.length > 1 ? step * i : innerW / 2),
    y: pad.t + innerH - (Number(p.value) / max) * innerH,
    p,
  }));
  let out = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="折线图">`;
  out += `<defs><linearGradient id="lcFill" x1="0" y1="0" x2="0" y2="1">
    <stop offset="0%" stop-color="#2563eb" stop-opacity=".22"/>
    <stop offset="100%" stop-color="#2563eb" stop-opacity="0"/></linearGradient></defs>`;
  ticks(max).forEach((t, i) => {
    const y = pad.t + innerH - (t / max) * innerH;
    out += `<line x1="${pad.l}" y1="${y}" x2="${W - pad.r}" y2="${y}" stroke="${GRID}" stroke-width="1" ${i === 0 ? '' : 'stroke-dasharray="3 3"'}/>`;
    out += `<text x="${pad.l - 8}" y="${y + 3.5}" text-anchor="end" fill="${MUTED}" font-size="10">${fmtNum(t, 0)}</text>`;
  });
  const d = xy.map((v, i) => `${i === 0 ? 'M' : 'L'}${v.x.toFixed(1)},${v.y.toFixed(1)}`).join(' ');
  const area = `${d} L${xy[xy.length - 1].x.toFixed(1)},${pad.t + innerH} L${xy[0].x.toFixed(1)},${pad.t + innerH} Z`;
  out += `<path d="${area}" fill="url(#lcFill)"/>`;
  out += `<path d="${d}" fill="none" stroke="#2563eb" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`;
  xy.forEach((v) => {
    out += `<circle cx="${v.x}" cy="${v.y}" r="3.6" fill="#fff" stroke="#2563eb" stroke-width="2"><title>${escapeHtml(v.p.label)}: ${fmtNum(v.p.value)}</title></circle>`;
    out += `<text x="${v.x}" y="${v.y - 10}" text-anchor="middle" fill="${TEXT}" font-size="10" font-weight="600">${fmtNum(v.p.value, Number(v.p.value) % 1 === 0 ? 0 : 1)}</text>`;
    out += `<text x="${v.x}" y="${H - 18}" text-anchor="middle" fill="${MUTED}" font-size="10.5">${escapeHtml(truncate(v.p.label, 9))}</text>`;
  });
  return out + '</svg>';
}

/** 环形饼图（中间留白显示总量） */
export function pieChart(points, opts = {}) {
  const list = (points || []).filter((p) => Number(p.value) > 0);
  if (!list.length) return emptyChart('暂无可绘制的数据');
  const W = 300, H = 240, cx = 150, cy = 116, r = 82, inner = 48;
  const total = list.reduce((s, p) => s + Number(p.value), 0);
  let angle = -Math.PI / 2;
  let out = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="饼图">`;
  list.forEach((p, i) => {
    const frac = Number(p.value) / total;
    const next = angle + frac * Math.PI * 2;
    const large = frac > 0.5 ? 1 : 0;
    const x1 = cx + r * Math.cos(angle), y1 = cy + r * Math.sin(angle);
    const x2 = cx + r * Math.cos(next), y2 = cy + r * Math.sin(next);
    const xi2 = cx + inner * Math.cos(next), yi2 = cy + inner * Math.sin(next);
    const xi1 = cx + inner * Math.cos(angle), yi1 = cy + inner * Math.sin(angle);
    const color = COLORS[i % COLORS.length];
    out += `<path d="M${x1.toFixed(1)},${y1.toFixed(1)} A${r},${r} 0 ${large},1 ${x2.toFixed(1)},${y2.toFixed(1)} L${xi2.toFixed(1)},${yi2.toFixed(1)} A${inner},${inner} 0 ${large},0 ${xi1.toFixed(1)},${yi1.toFixed(1)} Z" fill="${color}" opacity=".9"><title>${escapeHtml(p.label)}: ${fmtNum(p.value)} (${(frac * 100).toFixed(1)}%)</title></path>`;
    angle = next;
  });
  out += `<text x="${cx}" y="${cy - 2}" text-anchor="middle" fill="${TEXT}" font-size="11">合计</text>`;
  out += `<text x="${cx}" y="${cy + 17}" text-anchor="middle" fill="#1c2536" font-size="17" font-weight="700">${fmtNum(total, total % 1 === 0 ? 0 : 1)}</text>`;
  return out + '</svg>';
}

/** 单一百分比进度环 */
export function ringChart(percent, opts = {}) {
  const label = opts.label || '占比';
  const color = opts.color || '#2563eb';
  const pct = Math.max(0, Math.min(1, Number(percent) || 0));
  const W = 120, H = 120, cx = 60, cy = 60, r = 46, C = 2 * Math.PI * r;
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${escapeHtml(label)}">
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="#eef1f6" stroke-width="11"/>
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="11"
      stroke-linecap="round" stroke-dasharray="${(C * pct).toFixed(1)} ${C.toFixed(1)}"
      transform="rotate(-90 ${cx} ${cy})"/>
    <text x="${cx}" y="${cy + 1}" text-anchor="middle" fill="#1c2536" font-size="20" font-weight="700">${(pct * 100).toFixed(1)}%</text>
    <text x="${cx}" y="${cy + 18}" text-anchor="middle" fill="${MUTED}" font-size="10">${escapeHtml(label)}</text>
  </svg>`;
}

/** 迷你趋势线（概览卡用） */
export function sparkline(values, opts = {}) {
  const list = (values || []).map(Number).filter(Number.isFinite);
  if (list.length < 2) return emptyChart('数据点不足');
  const W = 200, H = 46, pad = 3;
  const max = Math.max(...list), min = Math.min(...list);
  const span = max - min || 1;
  const xy = list.map((v, i) => ({
    x: pad + (i / (list.length - 1)) * (W - pad * 2),
    y: pad + (1 - (v - min) / span) * (H - pad * 2),
  }));
  const d = xy.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
  const color = opts.color || '#2563eb';
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="趋势图">
    <path d="${d} L${W - pad},${H - pad} L${pad},${H - pad} Z" fill="${color}" opacity=".10"/>
    <path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>
  </svg>`;
}

/** 参数扫描：相对基线的正负 delta 条 */
export function deltaBars(rows, opts = {}) {
  const list = rows || [];
  if (!list.length) return emptyChart('暂无扫描结果');
  const W = 620, rowH = 32, pad = { l: 110, r: 16, t: 8, b: 8 };
  const H = pad.t + pad.b + list.length * rowH;
  const mid = pad.l + (W - pad.l - pad.r) / 2;
  const half = (W - pad.l - pad.r) / 2;
  const maxAbs = Math.max(0.0001, ...list.map((r) => Math.abs(Number(r.recall_delta || 0))));
  let out = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="参数对比">`;
  out += `<line x1="${mid}" y1="${pad.t}" x2="${mid}" y2="${H - pad.b}" stroke="${GRID}" stroke-width="1.5"/>`;
  list.forEach((r, i) => {
    const v = Number(r.recall_delta || 0);
    const w = (Math.abs(v) / maxAbs) * half * 0.9;
    const y = pad.t + i * rowH + 6;
    const x = v >= 0 ? mid : mid - w;
    const color = v > 0 ? '#0f9d58' : v < 0 ? '#d92d20' : '#c9d2e0';
    out += `<text x="${pad.l - 8}" y="${y + 13}" text-anchor="end" fill="${MUTED}" font-size="10.5" font-family="monospace">${escapeHtml(r.label)}</text>`;
    out += `<rect x="${x}" y="${y}" width="${Math.max(w, 1)}" height="17" rx="3" fill="${color}" opacity=".85"><title>${escapeHtml(r.label)}: ${v > 0 ? '+' : ''}${v}</title></rect>`;
    out += `<text x="${W - pad.r}" y="${y + 13}" text-anchor="end" fill="${TEXT}" font-size="10" font-family="monospace">${v > 0 ? '+' : ''}${v.toFixed(2)}</text>`;
  });
  return out + '</svg>';
}

export function legend(points) {
  const list = points || [];
  return `<div class="chart-legend">${list.slice(0, 8).map((p, i) =>
    `<span><i style="background:${COLORS[i % COLORS.length]}"></i>${escapeHtml(p.label)} · ${fmtNum(p.value)}</span>`
  ).join('')}</div>`;
}

export function emptyChart(message) {
  return `<svg viewBox="0 0 620 120" role="img" aria-label="空图表">
    <rect x="0" y="0" width="620" height="120" fill="#fafbfd" rx="8"/>
    <text x="310" y="64" text-anchor="middle" fill="${MUTED}" font-size="12">${escapeHtml(message)}</text>
  </svg>`;
}

/** 按后端 chart payload 的 type 自动分派 */
export function renderChart(chart) {
  if (!chart) return emptyChart('暂无图表');
  const pts = chart.points || [];
  switch (chart.type) {
    case 'bar': return barChart(pts) + legend(pts);
    case 'line': return lineChart(pts);
    case 'pie': return pieChart(pts) + legend(pts);
    case 'metric': {
      const v = pts[0]?.value ?? 0;
      return `<div class="metric-big">
        <div class="mb-value">${fmtNum(v, v % 1 === 0 ? 0 : 2)}<span class="mb-unit">${escapeHtml(chart.unit || '')}</span></div>
        <div class="mb-label">${escapeHtml(chart.title || '查询结果')}</div>
      </div>`;
    }
    case 'empty': return emptyChart(chart.title || '暂无数据');
    default: return emptyChart('该结果集使用表格展示');
  }
}
