/* ============================================================
   views/datasets.js — 数据集导入 / 激活 / 删除 / 口径文档
   上传 CSV/JSON -> 独立可写 SQLite 库 -> 热重建 Schema RAG 与白名单
   ============================================================ */
import { qs, escapeHtml, fmtTime, icon, bus } from '../core.js';
import { api, safe } from '../api.js';
import { badge, card, note, toast, dataTable, emptyState } from '../components.js';

export const title = '数据集管理';
export const subtitle = '直连 MySQL 实时查询，或导入 CSV/JSON 建独立库；切换分析库、维护业务口径';

let state = { items: [], active: '', detail: null };

function formHtml() {
  return `
    <section class="card">
      <div class="card-head"><h2>${icon('activity', 15)} 导入新数据集</h2>
        <span class="text-muted" style="font-size:11px">CSV / JSON · 独立库 · 分析链路只读</span></div>
      <div class="form-grid">
        <label class="field"><span>数据集名称</span>
          <input id="dsName" class="input" placeholder="例如：门店月度指标" value="门店月度指标"></label>
        <label class="field"><span>目标表名</span>
          <input id="dsTable" class="input" placeholder="store_metrics" value="store_metrics"></label>
        <label class="field"><span>格式</span>
          <select id="dsFormat" class="input"><option value="csv">CSV</option><option value="json">JSON</option></select></label>
        <label class="field"><span>选择文件</span>
          <input id="dsFile" class="input" type="file" accept=".csv,.json,.txt"></label>
      </div>
      <label class="field" style="margin-top:10px"><span>文件内容（可直接粘贴，也可先选文件）</span>
        <textarea id="dsContent" class="input mono" rows="6" placeholder="month,store,revenue,orders\n2026-01,北京,12000,35">month,store,revenue,orders
2026-01,北京,12000,35
2026-01,上海,9800,28
2026-02,北京,15000,42
2026-02,深圳,7600,19</textarea></label>
      <label class="field" style="margin-top:10px"><span>业务口径（可选，会写进 RAG 索引）</span>
        <textarea id="dsNotes" class="input" rows="3" placeholder="revenue 为月度营收（元），仅统计已确认月份。">revenue 为月度营收（元），orders 为当月订单数。</textarea>
        <span class="text-muted" style="font-size:11px">这里只填业务口径；表关系与建表语句在下方数据集列表的「详情 / 关系」里</span></label>
      <div class="row" style="margin-top:12px;gap:8px">
        <button class="btn btn-primary" id="dsImportBtn">${icon('play', 14)} 导入并激活</button>
        <span class="text-muted" style="font-size:11px">导入后自动切换为该数据集，旧数据集保留可随时切回</span>
      </div>
    </section>`;
}

/* ---------------------------------------------------------------
   直连数据库：不搬数据，只登记连接。查询时实时读远端库。
   --------------------------------------------------------------- */
function connectHtml() {
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('zap', 15)} 连接数据库（MySQL 直连）</h2>
        <span class="text-muted" style="font-size:11px">不搬数据 · 实时查询 · 建议只读账号</span></div>
      <div class="form-grid">
        <label class="field"><span>数据集名称</span>
          <input id="myName" class="input" placeholder="例如：DVD 租赁库" value="MySQL 业务库"></label>
        <label class="field"><span>数据库名</span>
          <input id="myDatabase" class="input mono" placeholder="sakila" value="sakila"></label>
        <label class="field"><span>主机</span>
          <input id="myHost" class="input mono" value="127.0.0.1"></label>
        <label class="field"><span>端口</span>
          <input id="myPort" class="input mono" type="number" value="3306"></label>
        <label class="field"><span>用户名</span>
          <input id="myUser" class="input mono" value="root"></label>
        <label class="field"><span>密码</span>
          <input id="myPassword" class="input" type="password" placeholder="仅保存在本机数据集注册表"></label>
      </div>
      <label class="field" style="margin-top:10px"><span>业务口径（可选，会写进 RAG 索引）</span>
        <textarea id="myNotes" class="input" rows="3" placeholder="payment.amount 为单笔付款金额（元）。同一概念在 orders 与 order_items 中粒度不同，汇总时只取一个。"></textarea>
        <span class="text-muted" style="font-size:11px">这里只填业务口径；表关系与建表语句在下方数据集列表的「详情 / 关系」里</span></label>
      <div class="row" style="margin-top:12px;gap:8px;flex-wrap:wrap">
        <button class="btn" id="myTestBtn">${icon('activity', 14)} 测试连接</button>
        <button class="btn btn-primary" id="myConnectBtn">${icon('play', 14)} 连接并激活</button>
        <span class="text-muted" style="font-size:11px">连接后自动读取表结构与字段注释，并探测表之间的一对多关系</span>
      </div>
      <div id="myTestBox" style="margin-top:12px"></div>
    </section>`;
}

function testResultHtml(r) {
  const ro = r.readonly_account;
  const roBadge = ro === true ? badge('只读账号', 'green')
    : ro === false ? badge('读写账号', 'red') : badge('未知', 'gray');
  return `
    <div class="card" style="padding:12px;background:var(--surface-2)">
      <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center">
        ${badge('连接成功', 'green')} ${roBadge}
        <span class="mono" style="font-size:12px">${escapeHtml(r.server_version || '')}</span>
        <span class="text-muted" style="font-size:12px">${escapeHtml(r.database || '')} · ${escapeHtml(r.current_user || '')}</span>
      </div>
      <div class="text-muted" style="font-size:12px;margin-top:6px">
        共 ${r.table_total ?? r.table_count ?? 0} 张表${(r.tables || []).length ? '：' : ''}
        <span class="mono">${escapeHtml((r.tables || []).join('、'))}${(r.table_total || 0) > (r.tables || []).length ? ' …' : ''}</span>
      </div>
      ${ro === false ? `<div class="text-muted" style="font-size:12px;margin-top:6px;color:var(--warning,#c47f00)">
        当前是读写账号。系统查询走只读事务，但生产环境请改用 <span class="mono">GRANT SELECT</span> 的只读账号。</div>` : ''}
    </div>`;
}

function mysqlPayload(container) {
  const port = Number(qs('#myPort', container)?.value || 3306);
  return {
    name: qs('#myName', container)?.value?.trim() || '',
    host: qs('#myHost', container)?.value?.trim() || '127.0.0.1',
    port: Number.isFinite(port) ? port : 3306,
    user: qs('#myUser', container)?.value?.trim() || 'root',
    password: qs('#myPassword', container)?.value || '',
    database: qs('#myDatabase', container)?.value?.trim() || '',
    notes: qs('#myNotes', container)?.value || '',
  };
}

function listHtml() {
  const rows = state.items || [];
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('database', 15)} 已注册数据集</h2>
        ${badge(`${rows.length} 个`, 'gray')}</div>
      <div id="dsListBox">${rows.length ? dataTable(
        [
          { key: 'name', label: '名称' },
          { key: 'kind', label: '来源', render: (r) => r.kind === 'mysql'
            ? badge('MySQL 直连', 'blue') : escapeHtml(String(r.kind || '').toUpperCase()) },
          { key: 'table', label: '表 / 库' },
          { key: 'rows', label: '行数', render: (r) => r.kind === 'mysql' ? '—' : escapeHtml(String(r.rows ?? 0)) },
          { key: 'created_at', label: '创建时间', render: (r) => escapeHtml(fmtTime(r.created_at)) },
          { key: 'state', label: '状态', render: (r) => r.active ? badge('使用中', 'green') : badge('未激活', 'gray') },
          { key: 'ops', label: '操作', render: (r) => `
            <div class="row" style="gap:5px">
              <button class="btn btn-sm" data-detail="${escapeHtml(r.id)}">详情 / 关系</button>
              ${r.active ? '' : `<button class="btn btn-sm btn-primary" data-activate="${escapeHtml(r.id)}">激活</button>`}
              ${r.builtin ? '' : `<button class="btn btn-sm btn-danger" data-delete="${escapeHtml(r.id)}">删除</button>`}
            </div>` },
        ], rows, { compact: true, emptyTitle: '暂无数据集' }
      ) : emptyState('暂无数据集', '在上方连接一个 MySQL 库，或导入 CSV / JSON 文件')}</div>
    </section>`;
}

function relSourceLine(d) {
  const src = d.relation_sources;
  if (!src) return '';
  const parts = [
    ['人工', src.manual || 0], ['建表', src.ddl || 0], ['外键', src.foreign_key || 0],
    ['日志', src.log || 0], ['推断', src.inferred || 0],
  ].filter(([, n]) => n > 0)
    .map(([k, n]) => `${k} ${n}`);
  const skipped = src.skipped ? ` · 跳过 ${src.skipped} 条（表/字段对不上）` : '';
  return `<div class="text-muted" style="font-size:11px;margin-bottom:6px">当前 ${src.total || 0} 条关系：${parts.join(' / ') || '—'}；其中已确认 ${src.confirmed || 0} 条${skipped}</div>`;
}

function detailHtml() {
  const d = state.detail;
  if (!d) return `<section class="card section-gap">${note('点击数据集「详情」查看字段、预览数据与口径文档。', '')}</section>`;
  const isMysql = d.kind === 'mysql';
  const preview = d.preview || {};
  const cols = (d.columns?.length ? d.columns : (preview.columns || []).map((n) => ({ name: n, type: '' })))
    .map((c) => ({ key: c.name, label: c.type ? `${c.name} · ${c.type}` : c.name }));
  const conn = isMysql
    ? `<dt>连接</dt><dd class="mono">${escapeHtml(d.user || '')}@${escapeHtml(d.host || '')}:${escapeHtml(String(d.port ?? ''))}/${escapeHtml(d.database || '')}</dd>
       <dt>版本</dt><dd class="mono">${escapeHtml(d.server_version || '—')}</dd>
       <dt>账号</dt><dd>${d.readonly_account === true ? badge('只读账号', 'green') : d.readonly_account === false ? badge('读写账号', 'red') : badge('未知', 'gray')}</dd>`
    : '';
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('eye', 15)} ${escapeHtml(d.name || d.id)}</h2>
        ${d.active ? badge('使用中', 'green') : badge('未激活', 'gray')}
        ${isMysql ? badge('MySQL 直连', 'blue') : ''}</div>
      <dl class="kv" style="grid-template-columns:100px 1fr;margin-bottom:12px">
        <dt>ID</dt><dd class="mono">${escapeHtml(d.id)}</dd>
        ${conn}
        <dt>表</dt><dd class="mono">${escapeHtml(d.table || preview.table || '—')}</dd>
        <dt>行数</dt><dd>${isMysql ? '实时（不统计）' : escapeHtml(String(d.rows ?? 0))}</dd>
        <dt>字段</dt><dd>${(d.columns || []).map((c) => `<span class="pill">${escapeHtml(c.name)} <i>${escapeHtml(c.type)}</i></span>`).join(' ') || '—'}</dd>
      </dl>
      <div class="section-title">数据预览${isMysql && preview.table ? `（${escapeHtml(preview.table)}，实时读取前几行）` : ''}</div>
      ${preview.error ? note(`预览失败：${preview.error}`, '') : dataTable(cols, preview.rows || [], { compact: true, scroll: true, emptyTitle: '无预览数据' })}
      <div class="section-title" style="margin-top:14px">业务口径文档（保存后热重建 RAG 索引）</div>
      <textarea id="dsNotesEdit" class="input" rows="5">${escapeHtml(d.notes || '')}</textarea>
      <div class="row" style="margin-top:8px;gap:8px">
        <button class="btn btn-sm btn-primary" id="dsNotesSave">${icon('check', 13)} 保存口径并重建索引</button>
        <span class="text-muted" style="font-size:11px">对应后端：POST /datasets/{id}/notes</span>
      </div>
      <div class="section-title" style="margin-top:16px">表关系（人工声明，优先于自动探测）</div>
      ${relSourceLine(d)}
      <textarea id="dsRelationsEdit" class="input mono" rows="4" placeholder="一行一条：子表.字段 -> 父表.字段&#10;order_items.order_id -> orders.id    一对多&#10;留空 = 只用自动探测">${escapeHtml(d.relations_text || '')}</textarea>
      <div class="row" style="margin-top:8px;gap:8px">
        <button class="btn btn-sm btn-primary" id="dsRelationsSave">${icon('check', 13)} 保存关系并重建索引</button>
        <span class="text-muted" style="font-size:11px">改方向、补没有外键的库，都靠这里</span>
      </div>
      <div class="section-title" style="margin-top:16px">建表语句（上传 DDL，只取外键约束）</div>
      <textarea id="dsDdlEdit" class="input mono" rows="4" placeholder="CREATE TABLE orders ( ... FOREIGN KEY (customer_id) REFERENCES customers(id) );&#10;线上库没有外键时，用原始建表语句补上">${escapeHtml(d.ddl_text || '')}</textarea>
      <div class="row" style="margin-top:8px;gap:8px">
        <button class="btn btn-sm btn-primary" id="dsDdlSave">${icon('check', 13)} 保存建表语句并重建索引</button>
        <span class="text-muted" style="font-size:11px">对应后端：POST /datasets/{id}/ddl</span>
      </div>
      <div class="section-title" style="margin-top:16px">业务规则文档（「退款算不算销售额」这类问题）</div>
      <div class="text-muted" style="font-size:11.5px;margin-bottom:8px">
        这里写的是<b>怎么算、算不算</b>的业务规则，不是字段说明。表结构里查不到这类知识，
        模型没有它就会把口径用错，而且不报错。专属规则优先；没填则用全局规则库并标注来源。
      </div>
      <div id="dsKnowledgeBox" class="text-muted" style="font-size:12px">加载中…</div>
    </section>`;
}

/* ---------------------------------------------------------------
   业务规则文档编辑器
   为什么是「填文本 + 选文件」，而不是单给一个上传控件：
   规则往往是一次只改一条（比如财务说退款要冲减），能直接在框里改比
   每次重新导出整份 md 再上传顺手；选文件则用于首次导入已有文档。
   --------------------------------------------------------------- */
function knowledgeEditor(k) {
  const own = k.scope === 'dataset';
  return `
    <div class="row" style="gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:6px">
      ${own ? badge('专属规则', 'green') : badge('无专属 · 用全局兜底', 'gray')}
      <span class="mono text-muted" style="font-size:11px">${escapeHtml(k.path || '')}</span>
    </div>
    ${own ? '' : `<div class="text-muted" style="font-size:11.5px;margin-bottom:6px">
      当前没有专属规则，回答规则类问题时会读全局 <span class="mono">${escapeHtml(k.global_path || 'faq.md')}</span>，
      并在结果里标明「未必适用于本数据集」。想让本库有独立口径，就在下面写。 </div>`}
    <textarea id="dsKnowledgeEdit" class="input mono" rows="6" placeholder="## 退款规则&#10;退款单独记录，不计入销售额；销售额只统计状态为已完成的订单。&#10;&#10;## 对账差异&#10;财务口径含税，运营口径不含税，两者相差 13%。">${escapeHtml(k.text || '')}</textarea>
    <div class="row" style="margin-top:8px;gap:8px;flex-wrap:wrap;align-items:center">
      <button class="btn btn-sm btn-primary" id="dsKnowledgeSave">${icon('check', 13)} 保存规则</button>
      <label class="btn btn-sm" style="cursor:pointer">${icon('download', 13)} 选本地 md / txt
        <input id="dsKnowledgeFile" type="file" accept=".md,.markdown,.txt" style="display:none"></label>
      ${own ? `<button class="btn btn-sm btn-danger" id="dsKnowledgeClear">${icon('trash', 13)} 清空（退回全局）</button>` : ''}
      <span class="text-muted" style="font-size:11px">规则不进向量库，写完下一次提问即生效</span>
    </div>`;
}

async function loadKnowledge(container, id) {
  const box = qs('#dsKnowledgeBox', container);
  if (!box) return;
  const k = await safe(() => api.datasetKnowledge(id), null);
  if (!k) { box.innerHTML = `<div class="text-muted" style="font-size:12px">规则文档读取失败，可直接用接口或命令行上传</div>`; return; }
  box.innerHTML = knowledgeEditor(k);
  bindKnowledge(container, id);
}

function bindKnowledge(container, id) {
  const file = qs('#dsKnowledgeFile', container);
  if (file && typeof FileReader !== 'undefined') {
    file.onchange = () => {
      const f = file.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        const box = qs('#dsKnowledgeEdit', container);
        if (box) box.value = String(reader.result || '');
        toast({ type: 'info', title: '已读入文件', message: `${f.name}：确认内容后点「保存规则」才生效` });
      };
      reader.readAsText(f, 'utf-8');
    };
  }

  const save = qs('#dsKnowledgeSave', container);
  if (save) save.onclick = async () => {
    const text = qs('#dsKnowledgeEdit', container)?.value || '';
    save.disabled = true;
    const r = await safe(() => api.updateKnowledge(id, text), null);
    save.disabled = false;
    if (!r) return;
    const own = r.knowledge?.scope === 'dataset';
    toast({
      type: 'success',
      title: own ? '专属规则已保存' : '已清空，回到全局规则',
      message: own ? '这个数据集以后问规则类问题，优先读它' : '规则类问题将读全局规则库，并标注来源',
    });
    bus.emit('dataset:changed', r);
    loadKnowledge(container, id);
  };

  const clear = qs('#dsKnowledgeClear', container);
  if (clear) clear.onclick = async () => {
    const ok = typeof window !== 'undefined' && typeof window.confirm === 'function'
      ? window.confirm('清空后这个数据集就没有专属规则了，规则类问题会回到全局规则库。继续？')
      : true;
    if (!ok) return;
    const r = await safe(() => api.updateKnowledge(id, ''), null);
    if (!r) return;
    toast({ type: 'success', title: '已清空', message: '回到全局规则库兜底' });
    bus.emit('dataset:changed', r);
    loadKnowledge(container, id);
  };
}

async function load() {
  const d = await safe(() => api.datasets(), null);
  state.items = d?.items || [];
  state.active = d?.active || '';
  return d;
}

async function refresh(container) {
  await load();
  paint(container);
}

function paint(container) {
  const cur = (state.items || []).find((x) => x.active) || {};
  const isMysql = cur.kind === 'mysql';
  container.innerHTML = `
    <div class="grid cols-3" style="margin-bottom:14px">
      <div class="stat-card"><div class="stat-label">当前激活</div><div class="stat-value" style="font-size:17px">${escapeHtml(cur.name || '—')}</div><div class="stat-hint mono">${escapeHtml(state.active || '—')}</div></div>
      <div class="stat-card"><div class="stat-label">数据集总数</div><div class="stat-value">${(state.items || []).length}</div><div class="stat-hint">直连库 / 独立 SQLite 库</div></div>
      <div class="stat-card"><div class="stat-label">接入方式</div><div class="stat-value" style="font-size:17px">${isMysql ? 'MySQL 直连' : '本地库'}</div><div class="stat-hint">${isMysql ? '实时读取，不搬数据' : '导入文件，独立库隔离'}</div></div>
    </div>
    ${connectHtml()}
    ${formHtml()}
    ${note('直连库不搬数据，查询时实时读远端；本地导入链路用可写连接建独立库，在线查询链路始终以只读方式打开。表名/列名经正则白名单校验后才拼进 SQL，防止注入。', '')}
    ${listHtml()}
    <div id="dsDetailBox">${detailHtml()}</div>`;
  bind(container);
}

function bind(container) {
  const file = qs('#dsFile', container);
  if (file && typeof FileReader !== 'undefined') {
    file.onchange = () => {
      const f = file.files?.[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        const box = qs('#dsContent', container);
        if (box) box.value = String(reader.result || '');
        const fmt = qs('#dsFormat', container);
        if (fmt && f.name.toLowerCase().endsWith('.json')) fmt.value = 'json';
      };
      reader.readAsText(f, 'utf-8');
    };
  }

  const testBtn = qs('#myTestBtn', container);
  if (testBtn) testBtn.onclick = async () => {
    const payload = mysqlPayload(container);
    const box = qs('#myTestBox', container);
    if (!payload.database) { toast({ type: 'error', title: '缺少数据库名', message: '请填写要连接的库名' }); return; }
    testBtn.disabled = true;
    if (box) box.innerHTML = `<div class="text-muted" style="font-size:12px">正在连接 ${escapeHtml(payload.host)}:${payload.port} …</div>`;
    const r = await safe(() => api.testConnection(payload), null);
    testBtn.disabled = false;
    if (box) box.innerHTML = r ? testResultHtml(r) : '<div class="text-muted" style="font-size:12px">连接失败，详见弹窗提示</div>';
  };

  const connectBtn = qs('#myConnectBtn', container);
  if (connectBtn) connectBtn.onclick = async () => {
    const payload = mysqlPayload(container);
    if (!payload.name) { toast({ type: 'error', title: '缺少名称', message: '请给这个数据集起个名字' }); return; }
    if (!payload.database) { toast({ type: 'error', title: '缺少库名', message: '请填写要连接的库名' }); return; }
    connectBtn.disabled = true;
    connectBtn.textContent = '连接中…';
    const r = await safe(() => api.connectDatabase(payload), null);
    connectBtn.disabled = false;
    connectBtn.textContent = '连接并激活';
    if (!r) return;
    toast({
      type: 'success',
      title: '已连接并激活',
      message: `${r.name}：${r.tables?.length ?? r.table ?? '—'} 张表，索引 ${r.indexed_documents ?? '—'} 条文档`,
    });
    bus.emit('dataset:changed', r);
    await refresh(container);
  };

  const importBtn = qs('#dsImportBtn', container);
  if (importBtn) importBtn.onclick = async () => {
    const payload = {
      name: qs('#dsName', container)?.value?.trim() || '',
      format: qs('#dsFormat', container)?.value || 'csv',
      table: qs('#dsTable', container)?.value?.trim() || '',
      content: qs('#dsContent', container)?.value || '',
      notes: qs('#dsNotes', container)?.value || '',
    };
    if (!payload.content.trim()) { toast({ type: 'error', title: '缺少内容', message: '请先选择文件或粘贴数据' }); return; }
    importBtn.disabled = true;
    const r = await safe(() => api.importDataset(payload), null);
    importBtn.disabled = false;
    if (!r) return;
    toast({ type: 'success', title: '导入成功', message: `已激活「${r.name}」，索引 ${r.indexed_documents ?? '—'} 条文档` });
    bus.emit('dataset:changed', r);
    await refresh(container);
  };

  container.querySelectorAll('[data-activate]').forEach((btn) => {
    btn.onclick = async () => {
      const r = await safe(() => api.activateDataset(btn.dataset.activate), null);
      if (!r) return;
      toast({ type: 'success', title: '已切换数据集', message: `当前：${r.active}` });
      bus.emit('dataset:changed', r);
      await refresh(container);
    };
  });

  container.querySelectorAll('[data-delete]').forEach((btn) => {
    btn.onclick = async () => {
      const r = await safe(() => api.deleteDataset(btn.dataset.delete), null);
      if (!r) return;
      toast({ type: 'success', title: '已删除', message: `当前激活：${r.active}` });
      if (state.detail?.id === btn.dataset.delete) state.detail = null;
      await refresh(container);
    };
  });

  container.querySelectorAll('[data-detail]').forEach((btn) => {
    btn.onclick = async () => {
      const d = await safe(() => api.dataset(btn.dataset.detail), null);
      state.detail = d;
      const box = qs('#dsDetailBox', container);
      if (box) { box.innerHTML = detailHtml(); bindDetail(container); }
    };
  });

  bindDetail(container);
}

function bindDetail(container) {
  if (!state.detail) return;
  // 规则文档是异步取的（详情接口不返回它），渲染完卡片再单独填充
  loadKnowledge(container, state.detail.id);
  const btn = qs('#dsNotesSave', container);
  if (!btn) return;
  const id = state.detail.id;
  const after = (r, title) => {
    if (!r) return;
    const rel = r.relation_sources || {};
    toast({ type: 'success', title, message: `索引 ${r.indexed_documents ?? '—'} 条文档，关系 ${rel.total ?? r.relations ?? '—'} 条（已确认 ${rel.confirmed ?? '—'}）` });
    bus.emit('dataset:changed', r);
    refresh(container);
  };
  btn.onclick = async () => {
    const notes = qs('#dsNotesEdit', container)?.value || '';
    after(await safe(() => api.updateNotes(id, notes), null), '口径已保存');
  };
  const relBtn = qs('#dsRelationsSave', container);
  if (relBtn) relBtn.onclick = async () => {
    const text = qs('#dsRelationsEdit', container)?.value || '';
    after(await safe(() => api.updateRelations(id, text), null), '表关系已保存');
  };
  const ddlBtn = qs('#dsDdlSave', container);
  if (ddlBtn) ddlBtn.onclick = async () => {
    const text = qs('#dsDdlEdit', container)?.value || '';
    after(await safe(() => api.updateDdl(id, text), null), '建表语句已保存');
  };
}

export async function render(container) {
  container.innerHTML = `<div class="skeleton" style="height:320px"></div>`;
  await load();
  paint(container);
}
