/* ============================================================
   api.js — 后端接口封装 + SSE 流式解析
   统一错误处理，视图层不直接写 fetch
   ============================================================ */
import { bus } from './core.js';

async function request(path, { method = 'GET', body = null, signal } = {}) {
  const opts = { method, headers: { Accept: 'application/json' }, signal };
  if (body != null) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (e) {
    throw new Error(`网络请求失败：${e.message}`);
  }
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      detail = data.detail || detail;
    } catch (_) { /* 非 JSON 响应 */ }
    throw new Error(detail);
  }
  return res.json();
}

export const api = {
  get: (path, opts) => request(path, opts),
  post: (path, body, opts) => request(path, { method: 'POST', body, ...opts }),
  del: (path, opts) => request(path, { method: 'DELETE', ...opts }),

  health: () => request('/health'),
  config: () => request('/config'),
  metrics: () => request('/metrics'),
  schema: () => request('/schema'),
  catalog: (keyword = '') => request(`/catalog?keyword=${encodeURIComponent(keyword)}`),
  history: (limit = 30) => request(`/history?limit=${limit}`),
  audit: (limit = 50, status = '') => request(`/audit?limit=${limit}${status ? `&status=${status}` : ''}`),
  cache: () => request('/cache'),
  clearCache: () => request('/cache', { method: 'DELETE' }),
  conversations: () => request('/conversations'),
  conversation: (tid) => request(`/conversation/${encodeURIComponent(tid)}`),
  clearConversation: (tid) => request(`/conversation/${encodeURIComponent(tid)}`, { method: 'DELETE' }),
  result: (traceId) => request(`/result/${encodeURIComponent(traceId)}`),
  evaluate: (k = 4) => request(`/evaluate?k=${k}`, { method: 'POST' }),
  benchmark: (k = 4) => request(`/benchmark?k=${k}`),
  endpoints: () => request('/openapi-summary'),
  query: (payload) => request('/query', { method: 'POST', body: payload }),
  exportUrl: (traceId) => `/export/${encodeURIComponent(traceId)}`,

  datasets: () => request('/datasets'),
  dataset: (id) => request(`/datasets/${encodeURIComponent(id)}`),
  importDataset: (payload) => request('/datasets', { method: 'POST', body: payload }),
  activateDataset: (id) => request(`/datasets/${encodeURIComponent(id)}/activate`, { method: 'POST' }),
  deleteDataset: (id) => request(`/datasets/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  updateNotes: (id, notes) => request(`/datasets/${encodeURIComponent(id)}/notes`,
    { method: 'POST', body: { notes } }),
  updateRelations: (id, text) => request(`/datasets/${encodeURIComponent(id)}/relations`,
    { method: 'POST', body: { text } }),
  updateDdl: (id, text) => request(`/datasets/${encodeURIComponent(id)}/ddl`,
    { method: 'POST', body: { text } }),
  // 数据集专属业务规则文档：GET 看当前用哪份，POST 上传（空串 = 清空退回全局）
  datasetKnowledge: (id) => request(`/datasets/${encodeURIComponent(id)}/knowledge`),
  updateKnowledge: (id, text) => request(`/datasets/${encodeURIComponent(id)}/knowledge`,
    { method: 'POST', body: { text } }),
  // 外部参考（汇率/单位/节假日/税率）：读写 data/reference.json
  reference: () => request('/reference'),
  updateReference: (payload) => request('/reference', { method: 'POST', body: payload }),
  testConnection: (payload) => request('/datasets/test-connection', { method: 'POST', body: payload }),
  connectDatabase: (payload) => request('/datasets/connect', { method: 'POST', body: payload }),
  rag: () => request('/rag'),
  evaluateEmbeddings: (k = 4) => request(`/evaluate/embeddings?k=${k}`, { method: 'POST' }),
  agentStatus: () => request('/agent/status'),
  agentChat: (payload) => request('/agent/chat', { method: 'POST', body: payload }),
  // 人工确认回执：批准 / 拒绝一个被暂停的变更动作
  agentResume: (payload) => request('/agent/resume', { method: 'POST', body: payload }),
  agentPending: (threadId) => request(`/agent/pending?thread_id=${encodeURIComponent(threadId)}`),
  evaluateAgent: () => request('/evaluate/agent', { method: 'POST' }),
};

/**
 * SSE 流式问答：POST + ReadableStream 手动分帧。
 * 不用 EventSource，因为它只支持 GET，无法带 JSON body。
 */
export async function streamQuery(payload, onEvent, signal) {
  const res = await fetch('/chat/stream', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(payload),
    signal,
  });
  if (!res.ok) throw new Error(`流式请求失败：HTTP ${res.status}`);
  if (!res.body) throw new Error('浏览器不支持流式响应');

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let done = null;

  while (true) {
    const { value, done: finished } = await reader.read();
    if (finished) break;
    buffer += decoder.decode(value, { stream: true });
    // SSE 帧以空行分隔，兼容 \r\n
    const frames = buffer.split(/\r?\n\r?\n/);
    buffer = frames.pop() ?? '';
    for (const frame of frames) {
      const line = frame.split(/\r?\n/).find((l) => l.startsWith('data:'));
      if (!line) continue;
      const raw = line.slice(5).trim();
      if (!raw) continue;
      let event;
      try { event = JSON.parse(raw); } catch (e) { continue; }
      if (event.event === 'done') done = event.result;
      onEvent(event);
    }
  }
  if (buffer.trim()) {
    const line = buffer.split(/\r?\n/).find((l) => l.startsWith('data:'));
    if (line) {
      try {
        const event = JSON.parse(line.slice(5).trim());
        if (event.event === 'done') done = event.result;
        onEvent(event);
      } catch (_) { /* 忽略尾帧 */ }
    }
  }
  bus.emit('stream:finished', done);
  return done;
}

/** 统一包装：把加载态和错误提示交给调用方，避免每个视图重复写 try/catch。 */
export async function safe(fn, fallback = null) {
  try { return await fn(); } catch (e) {
    bus.emit('toast', { type: 'error', title: '请求失败', message: e.message });
    console.error('[api]', e);
    return fallback;
  }
}
