/* ============================================================
   views/settings.js — 设置、缓存、会话与接口速查
   ============================================================ */
import { qs, qsa, escapeHtml, icon, fmtPct, fmtTime } from '../core.js';
import { api, safe } from '../api.js';
import { card, badge, note, toast, dataTable, emptyState } from '../components.js';

export const title = '设置与接口';
export const subtitle = '运行配置、缓存与会话管理、API 速查';

function methodClass(m) {
  return ({ GET: 'm-get', POST: 'm-post', DELETE: 'm-delete' })[m] || 'm-get';
}

export async function render(container) {
  container.innerHTML = `
    <div class="grid cols-2">
      <section class="card">
        <div class="card-head"><h2>${icon('settings', 15)} 运行配置</h2>
          <span class="text-muted" style="font-size:11px">全部来自环境变量</span></div>
        <div id="configBox"><div class="skeleton" style="height:180px"></div></div>
      </section>
      <div class="stack">
        <section class="card">
          <div class="card-head"><h2>${icon('zap', 15)} 查询缓存</h2>
            <button class="btn btn-danger btn-sm" id="clearCacheBtn">${icon('trash', 13)} 清空</button></div>
          <div id="cacheBox"><div class="skeleton" style="height:120px"></div></div>
        </section>
        <section class="card">
          <div class="card-head"><h2>${icon('lock', 15)} 鉴权状态</h2></div>
          <div id="authBox"></div>
        </section>
      </div>
    </div>

    <section class="card section-gap">
      <div class="card-head"><h2>${icon('book', 15)} 外部参考数据</h2>
        <span class="text-muted" style="font-size:11px">汇率 / 单位换算 / 节假日 / 税率 · 系统自己查不到、也不该猜的东西</span></div>
      <div id="refBox"><div class="skeleton" style="height:160px"></div></div>
    </section>

    <section class="card section-gap">
      <div class="card-head"><h2>${icon('chat', 15)} 多轮会话</h2>
        <button class="btn btn-sm" id="convRefresh">${icon('refresh', 13)} 刷新</button></div>
      <div id="convBox">${emptyState('加载中…', '')}</div>
    </section>

    <section class="card section-gap">
      <div class="card-head"><h2>${icon('book', 15)} 接口速查</h2>
        <a class="link-btn" href="/docs" target="_blank" rel="noopener">打开 Swagger →</a></div>
      <div id="apiBox"><div class="skeleton" style="height:180px"></div></div>
    </section>

    <div class="section-gap">${note('本控制台是免构建的原生 ES Modules 应用，无需 Node 构建链、无外部 CDN，断网也能运行。样式与图表均为手写 CSS / SVG，方便逐行讲清实现。', '')}</div>`;

  const loadConfig = async () => {
    const d = await safe(() => api.config(), null);
    if (!d) return;
    const s = d.settings || {};
    const items = [
      ['模型模式', s.mode], ['模型名称', s.model],
      ['实际生成器', s.generator || '—'],
      ['大模型是否启用', s.llm_in_use ? '是（live，真实调用）' : '否（offline 规则）'],
      ['Embedding 后端', `${s.embedding_active || s.embedding_backend || 'hash'}${s.embedding_in_use ? '（语义向量，真实调用）' : '（本地哈希）'}`],
      ['当前编排路径', s.active_path === 'react' ? 'ReAct（模型自主选工具）' : 'LangGraph 五节点工作流'],
      ['ReAct 可用', s.react_available ? '可用' : '需 BI_MODE=live'],
      ['检索粒度', s.retrieval_level === 'table' ? '表级（先选表再展开）' : '文档级（按段取 Top-K）'],
      ...(s.retrieval_level === 'table'
        ? [['选中表数上限', s.table_k], ['上下文预算', `${s.context_chars} 字`]]
        : [['Schema Top-K', s.top_k]]),
      ['向量维度', s.embedding_dim], ['结果行上限', s.row_limit],
      ['缓存 TTL', `${s.cache_ttl} s`], ['缓存容量', s.cache_size],
      ['会话最大轮数', s.max_turns], ['允许的表', (s.tables || []).join('、')],
    ];
    qs('#configBox', container).innerHTML = `<div class="config-grid">${items.map(([k, v]) =>
      `<div><div class="field-label" style="margin-bottom:2px">${escapeHtml(k)}</div>
        <div class="mono" style="font-size:12px">${escapeHtml(String(v ?? '—'))}</div></div>`
    ).join('')}</div>`;
    qs('#authBox', container).innerHTML = `<dl class="kv" style="grid-template-columns:110px 1fr">
      <dt>状态</dt><dd>${d.auth?.enabled ? badge('已开启', 'green') : badge('未开启（本地演示）', 'gray')}</dd>
      <dt>请求头</dt><dd>${escapeHtml(d.auth?.header || '—')}</dd>
      <dt>说明</dt><dd style="font-family:var(--font)">设置 BI_AUTH_ENABLED 与 BI_API_KEY 后，写接口需带密钥</dd>
    </dl>`;
  };

  const loadCache = async () => {
    const d = await safe(() => api.cache(), null);
    if (!d) return;
    const s = d.stats || {};
    qs('#cacheBox', container).innerHTML = `
      <div class="grid cols-3" style="gap:10px">
        <div><div class="field-label" style="margin-bottom:2px">命中率</div><strong style="font-size:18px">${fmtPct(s.hit_rate ?? 0)}</strong></div>
        <div><div class="field-label" style="margin-bottom:2px">已缓存</div><strong style="font-size:18px">${s.size ?? 0}<small style="font-size:11px;color:var(--muted)"> / ${s.max_size ?? 0}</small></strong></div>
        <div><div class="field-label" style="margin-bottom:2px">命中 / 未命中</div><strong style="font-size:18px">${s.hits ?? 0} / ${s.misses ?? 0}</strong></div>
      </div>
      <div class="divider"></div>
      <div style="font-size:11.5px;color:var(--muted)">${(d.items || []).length
        ? (d.items || []).map((i) => `<div class="api-item"><span class="api-path" style="font-size:11px">${escapeHtml(i.question)}</span>
            <span class="api-name">${i.age_seconds}s 前</span></div>`).join('')
        : '缓存为空'}</div>`;
  };

  const loadConv = async () => {
    const d = await safe(() => api.conversations(), { items: [] });
    const items = d.items || [];
    qs('#convBox', container).innerHTML = dataTable([
      { key: 'thread_id', label: 'Thread ID', render: (r) => `<span class="mono">${escapeHtml(r.thread_id)}</span>` },
      { key: 'turns', label: '轮数', align: 'right' },
      { key: 'updated_at', label: '最后活动', render: (r) => `<span class="mono" style="font-size:11px">${fmtTime(r.updated_at)}</span>` },
      { key: 'thread_id', label: '操作', render: (r) => `<button class="link-btn" data-clear="${escapeHtml(r.thread_id)}">清空</button>` },
    ], items, { compact: true, emptyTitle: '暂无会话', emptyDesc: '在智能问答页开启多轮追问后会产生会话' });
    qs('#convBox', container).querySelectorAll('[data-clear]').forEach((btn) => {
      btn.onclick = async () => {
        await safe(() => api.clearConversation(btn.dataset.clear), null);
        toast({ type: 'success', title: '已清空', message: '该会话的上下文已清除', timeout: 2000 });
        loadConv();
      };
    });
  };

  /* ---------------- 外部参考数据 ----------------
     为什么不直接给一个 JSON 文本框：这些值要贴进提示词给模型看，
     改的通常是一两个数字（汇率、税率），按主题分行编辑比整段 JSON 安全，
     也顺手把「谁给的、哪天更新」一并记住 —— 模型能不能说清数据来源，
     全靠这几个字段。 */
  const refEntryHtml = (key = '', value = '') => `
    <div class="row" data-entry style="gap:6px;margin-bottom:6px;align-items:center">
      <input class="input mono" data-entry-key style="flex:0 0 170px" value="${escapeHtml(key)}" placeholder="条目名，如 USD/CNY">
      <input class="input" data-entry-value style="flex:1" value="${escapeHtml(value)}" placeholder="值，如 7.10（财务部 2026-12-08 汇率表）">
      <button class="btn btn-sm" data-act="entry-remove" title="删除这一条">${icon('x', 12)}</button>
    </div>`;

  const refTopicHtml = (title, entries) => {
    const rows = Object.entries(entries || {});
    return `
      <div class="card" data-topic style="padding:10px;background:var(--surface-2);margin-bottom:8px">
        <div class="row" style="gap:8px;align-items:center">
          <input class="input" data-topic-name style="max-width:220px" value="${escapeHtml(title)}" placeholder="主题名，如 汇率">
          <button class="btn btn-sm btn-danger" data-act="topic-remove">${icon('trash', 13)} 删除主题</button>
        </div>
        <div data-entry-list style="margin-top:8px">
          ${rows.length ? rows.map(([k, v]) => refEntryHtml(k, v)).join('') : refEntryHtml()}
        </div>
        <button class="btn btn-sm" data-act="entry-add">${icon('play', 12)} 加一条</button>
      </div>`;
  };

  const refHtml = (d) => {
    const meta = d.meta || {};
    const topics = d.topics || {};
    return `
      <div class="grid cols-3" style="gap:10px;margin-bottom:10px">
        <label class="field"><span>数据来源</span>
          <input id="refSource" class="input" value="${escapeHtml(meta.source || '本地编辑')}" placeholder="谁给的，如 财务部汇率表"></label>
        <label class="field"><span>更新日期</span>
          <input id="refUpdated" class="input mono" value="${escapeHtml(meta.updated_at || '')}" placeholder="2026-12-08"></label>
        <label class="field"><span>是否可能过期</span>
          <select id="refStale" class="input">
            <option value="0"${meta.stale ? '' : ' selected'}>否（当前有效）</option>
            <option value="1"${meta.stale ? ' selected' : ''}>是（演示值 / 待更新）</option>
          </select></label>
      </div>
      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px">
        ${d.exists ? badge('读自文件', 'blue') : badge('内置兜底（文件不存在）', 'gray')}
        ${meta.stale ? badge('已标注可能过期', 'amber') : ''}
        <span class="mono text-muted" style="font-size:11px">${escapeHtml(d.path || '')}</span>
      </div>
      <div id="refTopics">${Object.entries(topics).map(([t, e]) => refTopicHtml(t, e)).join('')}</div>
      <div class="row" style="margin-top:10px;gap:8px;flex-wrap:wrap;align-items:center">
        <button class="btn btn-sm btn-primary" id="refSave">${icon('check', 13)} 保存</button>
        <button class="btn btn-sm" data-act="topic-add">${icon('play', 12)} 加主题</button>
        <button class="btn btn-sm" data-act="ref-reload">${icon('refresh', 12)} 从文件重读</button>
        <span class="text-muted" style="font-size:11px">保存后下一次问答就用新值；查不到的仍然明说查不到</span>
      </div>`;
  };

  const collectRef = (container) => {
    const topics = {};
    let error = '';
    qsa('#refTopics [data-topic]', container).forEach((block) => {
      const title = qs('[data-topic-name]', block)?.value?.trim() || '';
      if (!title) { error = error || '有个主题没填名字'; return; }
      if (topics[title]) { error = error || `主题「${title}」重复了`; return; }
      const rows = {};
      qsa('[data-entry]', block).forEach((row) => {
        const key = qs('[data-entry-key]', row)?.value?.trim() || '';
        if (!key) return;
        if (rows[key] !== undefined) { error = error || `主题「${title}」里的「${key}」重复了`; return; }
        rows[key] = qs('[data-entry-value]', row)?.value || '';
      });
      if (!Object.keys(rows).length) { error = error || `主题「${title}」是空的，至少填一条`; return; }
      topics[title] = rows;
    });
    return {
      topics,
      error,
      source: qs('#refSource', container)?.value?.trim() || '本地编辑',
      updated_at: qs('#refUpdated', container)?.value?.trim() || '',
      stale: (qs('#refStale', container)?.value || '0') === '1',
    };
  };

  const loadReference = async () => {
    const box = qs('#refBox', container);
    if (!box) return;
    const d = await safe(() => api.reference(), null);
    if (!d) { box.innerHTML = `<div class="text-muted" style="font-size:12px">外部参考读取失败</div>`; return; }
    box.innerHTML = refHtml(d);

    box.onclick = (e) => {
      const btn = e.target?.closest?.('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      const topicBlock = btn.closest('[data-topic]');
      if (act === 'topic-add') {
        qs('#refTopics', container)?.insertAdjacentHTML('beforeend', refTopicHtml('新主题', {}));
      } else if (act === 'topic-remove') {
        topicBlock?.remove();
      } else if (act === 'entry-add') {
        topicBlock?.querySelector('[data-entry-list]')?.insertAdjacentHTML('beforeend', refEntryHtml());
      } else if (act === 'entry-remove') {
        btn.closest('[data-entry]')?.remove();
      } else if (act === 'ref-reload') {
        loadReference();
      }
    };

    qs('#refSave', container).onclick = async () => {
      const { topics, error, source, updated_at, stale } = collectRef(container);
      if (error) { toast({ type: 'error', title: '先改一下', message: error }); return; }
      if (!Object.keys(topics).length) { toast({ type: 'error', title: '没有内容可保存', message: '至少要留一个主题和一条内容' }); return; }
      const btn = qs('#refSave', container);
      btn.disabled = true;
      const r = await safe(() => api.updateReference({ topics, source, updated_at, stale }), null);
      btn.disabled = false;
      if (!r) return;
      toast({ type: 'success', title: '外部参考已保存', message: `${Object.keys(topics).length} 个主题，下一次问答即生效` });
      loadReference();
    };
  };

  const loadApi = async () => {
    const d = await safe(() => api.endpoints(), { endpoints: [] });
    const list = (d.endpoints || []).filter((e) => e.method && !['HEAD', 'OPTIONS'].includes(e.method));
    qs('#apiBox', container).innerHTML = list.length
      ? list.map((e) => `<div class="api-item">
          <span class="api-method ${methodClass(e.method)}">${escapeHtml(e.method)}</span>
          <span class="api-path">${escapeHtml(e.path)}</span>
          <span class="api-name">${escapeHtml(e.name || '')}</span>
        </div>`).join('')
      : emptyState('接口列表为空');
  };

  qs('#clearCacheBtn', container).onclick = async () => {
    await safe(() => api.clearCache(), null);
    toast({ type: 'success', title: '缓存已清空', timeout: 1800 });
    loadCache();
  };
  qs('#convRefresh', container).onclick = loadConv;
  await Promise.all([loadConfig(), loadCache(), loadConv(), loadApi(), loadReference()]);
}
