/* ============================================================
   views/agent.js — Agent 实验室：自纠错回环 + ReAct 工具调用
   offline 也能演示自纠；ReAct 需要 BI_MODE=live，缺配置时如实提示
   ============================================================ */
import { qs, escapeHtml, icon } from '../core.js';
import { api, safe } from '../api.js';
import { badge, note, toast, codeBlock, stepsLine, dataTable, emptyState } from '../components.js';

export const title = 'Agent 实验室';
export const subtitle = '自纠错回环、工具调用 Agent 与决策轨迹';

let state = { status: null, workflow: null, react: null };

function statusHtml() {
  const s = state.status || {};
  return `
    <div class="grid cols-2">
      <section class="card">
        <div class="card-head"><h2>${icon('cpu', 15)} ReAct Agent 状态</h2>
          ${badge(s.available ? '可用' : '需 live 模式', s.available ? 'green' : 'amber')}</div>
        <dl class="kv" style="grid-template-columns:110px 1fr">
          <dt>模型模式</dt><dd class="mono">${escapeHtml(s.mode || '—')}</dd>
          <dt>模型</dt><dd class="mono">${escapeHtml(s.model || '—')}</dd>
          <dt>自纠上限</dt><dd>${escapeHtml(String(s.max_retries ?? '—'))} 次</dd>
          <dt>确认闸门</dt><dd>${s.hitl ? badge('已开启', 'green') : badge('已关闭', 'gray')}${(s.pending_approvals || 0) > 0 ? ` <span class="pill">待确认 ${s.pending_approvals}</span>` : ''}</dd>
          <dt>可用工具</dt><dd>${(s.tools || []).map((t) => `<span class="pill primary">${escapeHtml(t)}</span>`).join(' ') || '—'}</dd>
          <dt>说明</dt><dd style="font-family:var(--font)">${escapeHtml(s.reason || '—')}</dd>
        </dl>
      </section>
      <section class="card">
        <div class="card-head"><h2>${icon('activity', 15)} 两条编排路径</h2></div>
        <div class="flow-steps">
          <div class="flow-node"><b>01</b> Workflow：确定性五节点 + 自纠回环，offline 可回归</div>
          <div class="flow-node"><b>02</b> ReAct：模型自主选工具、多步推理，需真模型</div>
          <div class="flow-node"><b>03</b> 两者共用 Schema RAG、SQL 安全闸门与只读连接</div>
        </div>
        ${note('安全类错误（DDL / 越权表 / 多语句）一律直接 reject，不给模型「重写」攻击语句的机会；只有语法错误与空输出才进入自纠回环。', '')}
      </section>
    </div>`;
}

function workflowHtml() {
  const r = state.workflow;
  const attempts = r?.attempts || [];
  const extra = r ? `
    <div class="section-title" style="margin-top:12px">执行路径</div>
    ${stepsLine(r.steps || [])}
    <div class="section-title" style="margin-top:12px">自纠轨迹（${r.retry_count || 0} 次）</div>
    ${attempts.length ? dataTable([
      { key: 'round', label: '轮次' },
      { key: 'sql', label: '失败 SQL', render: (a) => `<code class="mono" style="font-size:11px">${escapeHtml(a.sql || '')}</code>` },
      { key: 'reason', label: '失败原因', render: (a) => escapeHtml(a.reason || '') },
      { key: 'revised_to', label: '重写为', render: (a) => `<code class="mono" style="font-size:11px">${escapeHtml(a.revised_to || '')}</code>` },
    ], attempts, { compact: true, scroll: true }) : emptyState('本次无需自纠', '生成的 SQL 一次通过校验')}
    <div style="margin-top:10px">${codeBlock(r.sql, '最终执行的 SQL')}</div>` : '';
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('refresh', 15)} 工作流自纠演示</h2>
        <button class="btn btn-sm btn-primary" id="wfDemoBtn">${icon('play', 13)} 运行「演示自纠」</button></div>
      ${note('离线生成器故意产出一条安全但语法错误的 SQL（SELECT FROM orders WHERE），validate 的 EXPLAIN 预检失败后，条件边路由到 revise 节点，把错误原因回灌生成器重写，再回到 validate —— 这就是图上的循环边。', '')}
      ${r ? `<div class="result-answer" style="margin-top:10px">${escapeHtml(r.answer || '—')} ${badge(r.status === 'ok' ? '自纠成功' : '拦截', r.status === 'ok' ? 'green' : 'red')}</div>` : ''}
      ${extra}
    </section>`;
}

function reactHtml() {
  const r = state.react;
  const traj = r?.trajectory || [];
  const card = r?.confirmation?.proposal;
  const confirmHtml = (r?.status === 'awaiting_confirmation' && card) ? `
    <div class="card" style="margin-top:12px">
      <div class="card-head"><h3 style="margin:0;font-size:14px">需要确认：${escapeHtml(card.action || '变更操作')}</h3>${badge('变更类', 'amber')}</div>
      <dl class="kv" style="grid-template-columns:96px 1fr;margin-top:8px">
        <dt>目标数据集</dt><dd>${escapeHtml(card.dataset_name || '—')}</dd>
        <dt>影响面</dt><dd style="font-family:var(--font)">${escapeHtml(card.impact || '')}</dd>
        <dt>可否回滚</dt><dd>${card.reversible ? badge('可回滚', 'green') : badge('不可回滚', 'red')}</dd>
        <dt>回滚方式</dt><dd style="font-family:var(--font)">${escapeHtml(card.rollback || '')}</dd>
      </dl>
      ${codeBlock(card.sql || '', '确认之后才会执行的 SQL')}
      <div class="row" style="gap:8px;margin-top:8px">
        <button class="btn btn-sm btn-primary" id="approveBtn">批准并执行</button>
        <button class="btn btn-sm" id="denyBtn">拒绝</button>
      </div>
      ${note('暂停发生在执行之前：点「拒绝」不会写任何文件，会话会继续。命令式确认不靠模型自觉，而是图上的 interrupt。', '')}
    </div>` : '';
  let body = '';
  if (r?.status === 'unavailable') {
    body = `<div style="margin-top:10px">${note(escapeHtml(r.reason || ''), 'warn')}</div>`;
  } else if (r) {
    body = `
      ${confirmHtml}
      <div class="result-answer" style="margin-top:10px">${escapeHtml(r.answer || (r.status === 'awaiting_confirmation' ? '（已暂停，等待确认）' : '（无最终回答）'))}</div>
      <div class="section-title" style="margin-top:12px">决策轨迹（${traj.length} 步）</div>
      ${traj.length ? dataTable([
        { key: 'step', label: '#' },
        { key: 'kind', label: '类型', render: (t) => badge(t.kind === 'decision' ? '模型决策' : t.kind === 'tool_result' ? '工具结果' : '最终回答', t.kind === 'decision' ? 'blue' : t.kind === 'tool_result' ? 'purple' : 'green') },
        { key: 'name', label: '工具', render: (t) => escapeHtml(t.name || (t.calls || []).map((c) => c.name).join(', ') || '—') },
        { key: 'content', label: '内容', render: (t) => `<span class="mono" style="font-size:11px;white-space:pre-wrap">${escapeHtml((t.content || JSON.stringify(t.calls || []) || '').slice(0, 300))}</span>` },
      ], traj, { compact: true, scroll: true }) : emptyState('无轨迹', '模型未产生工具调用')}`;
  }
  return `
    <section class="card section-gap">
      <div class="card-head"><h2>${icon('sparkles', 15)} ReAct 工具调用</h2>
        ${badge((state.status?.available) ? 'live' : 'offline', (state.status?.available) ? 'green' : 'gray')}</div>
      <div class="row" style="gap:8px;margin-top:8px">
        <input id="reactQuestion" class="input" style="flex:1" placeholder="例如：有哪些表？每个品类销售额是多少？" value="有哪些表？每个品类的销售额是多少？">
        <button class="btn btn-primary" id="reactRunBtn">${icon('play', 14)} 运行 Agent</button>
      </div>
      <div class="text-muted" style="font-size:11px;margin-top:6px">可用工具：${(state.status?.tools || []).map((t) => `<span class="pill">${escapeHtml(t)}</span>`).join(' ')}</div>
      ${body}
    </section>`;
}

function paint(container) {
  container.innerHTML = statusHtml() + workflowHtml() + reactHtml();
  const wf = qs('#wfDemoBtn', container);
  if (wf) wf.onclick = async () => {
    wf.disabled = true;
    const r = await safe(() => api.query({ question: '演示自纠', thread_id: 'agent-demo' }), null);
    wf.disabled = false;
    if (!r) return;
    state.workflow = r;
    toast({ type: r.status === 'ok' ? 'success' : 'error', title: '演示完成', message: `自纠 ${r.retry_count || 0} 次 · ${r.status}` });
    paint(container);
  };
  const run = qs('#reactRunBtn', container);
  if (run) run.onclick = async () => {
    const q = qs('#reactQuestion', container)?.value?.trim();
    if (!q) { toast({ type: 'error', title: '缺少问题', message: '请先输入问题' }); return; }
    run.disabled = true;
    const r = await safe(() => api.agentChat({ question: q, thread_id: 'react-demo' }), null);
    run.disabled = false;
    if (!r) return;
    state.react = r;
    const type = r.status === 'unavailable' ? 'info' : r.status === 'awaiting_confirmation' ? 'info' : 'success';
    toast({ type, title: 'Agent 返回', message: r.status });
    paint(container);
  };
  for (const [id, approved] of [['#approveBtn', true], ['#denyBtn', false]]) {
    const btn = qs(id, container);
    if (!btn) continue;
    btn.onclick = async () => {
      const tid = state.react?.thread_id || 'react-demo';
      btn.disabled = true;
      const r = await safe(() => api.agentResume({ thread_id: tid, approved }), null);
      if (!r) { btn.disabled = false; return; }
      state.react = r;
      toast({ type: approved ? 'success' : 'info', title: approved ? '已批准' : '已拒绝', message: r.status });
      paint(container);
    };
  }
}

export async function render(container) {
  container.innerHTML = `<div class="skeleton" style="height:320px"></div>`;
  state.status = await safe(() => api.agentStatus(), null);
  paint(container);
}
