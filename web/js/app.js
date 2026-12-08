/* ============================================================
   app.js — 应用入口：导航、全局状态、健康检查
   ============================================================ */
import { qs, qsa, icon, bus } from './core.js';
import { api, safe } from './api.js';
import { store } from './store.js';
import { createRouter } from './router.js';
import { toast } from './components.js';

import * as overview from './views/overview.js';
import * as chat from './views/chat.js';
import * as schema from './views/schema.js';
import * as history from './views/history.js';
import * as evaluation from './views/evaluation.js';
import * as audit from './views/audit.js';
import * as settings from './views/settings.js';
import * as datasets from './views/datasets.js';
import * as rag from './views/rag.js';
import * as agent from './views/agent.js';

const routes = {
  overview, chat, schema, history, evaluation, audit, settings,
  datasets, rag, agent,
};

function paintIcons() {
  qsa('[data-icon]').forEach((node) => {
    if (!node.dataset.iconPainted) {
      node.innerHTML = icon(node.dataset.icon, 17);
      node.dataset.iconPainted = '1';
    }
  });
}

async function loadHealth() {
  const dot = qs('#healthDot');
  const text = qs('#healthText');
  const sub = qs('#modeText');
  const badge = qs('#modeBadge');
  dot.className = 'dot loading';
  text.textContent = '连接中…';

  const [health, config] = await Promise.all([
    safe(() => api.health(), null),
    safe(() => api.config(), null),
  ]);
  if (health?.status === 'ok') {
    dot.className = 'dot ok';
    text.textContent = '服务正常';
    const mode = health.mode || 'offline';
    sub.textContent = `${mode} · ${health.generator || '规则生成器'}`;
    badge.textContent = mode;
    badge.classList.toggle('live', mode === 'live');
  } else {
    dot.className = 'dot err';
    text.textContent = '服务不可用';
    sub.textContent = '请确认 uvicorn app.api:app 已启动';
  }
  store.set({ health, config });
}

function bindShell(router) {
  qs('#menuToggle').onclick = () => qs('#sidebar').classList.toggle('open');
  qs('#refreshBtn').onclick = () => {
    router.reload();
    toast({ type: 'success', title: '已刷新', timeout: 1500 });
  };
  // 点击主内容区时收起移动端侧栏
  qs('#view').addEventListener('click', (e) => {
    if (window.innerWidth <= 960 && !e.target.closest('a')) qs('#sidebar').classList.remove('open');
  });
  window.addEventListener('unhandledrejection', (e) => {
    console.error('[unhandled]', e.reason);
  });
}

async function main() {
  paintIcons();
  const router = createRouter(routes, 'overview');
  bindShell(router);
  await loadHealth();
  router.start();
  bus.emit('app:ready');
}

main();
