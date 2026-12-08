/* ============================================================
   router.js — hash 路由
   每个视图导出 { title, subtitle, render(container) -> Promise|void }
   ============================================================ */
import { qs, qsa } from './core.js';

export function createRouter(routes, defaultRoute = 'overview') {
  let current = null;
  const viewRoot = qs('#view');
  const titleEl = qs('#pageTitle');
  const subtitleEl = qs('#pageSubtitle');

  function parseHash() {
    const raw = location.hash.replace(/^#\/?/, '').trim();
    const [name, query = ''] = raw.split('?');
    return { name: name || defaultRoute, params: new URLSearchParams(query) };
  }

  function syncNav(name) {
    qsa('.nav-item').forEach((a) => {
      a.classList.toggle('active', a.dataset.route === name);
    });
  }

  async function navigate() {
    const { name, params } = parseHash();
    const route = routes[name] || routes[defaultRoute];
    const routeName = routes[name] ? name : defaultRoute;
    if (!route) return;
    current = routeName;
    syncNav(routeName);
    titleEl.textContent = route.title;
    subtitleEl.textContent = route.subtitle || '';
    qs('#sidebar')?.classList.remove('open');
    viewRoot.innerHTML = '<div class="loading-block"><div class="spinner"></div><span>加载中…</span></div>';
    try {
      await route.render(viewRoot, params);
      viewRoot.classList.remove('fade-in');
      void viewRoot.offsetWidth; // 触发重绘以重放动画
      viewRoot.classList.add('fade-in');
    } catch (e) {
      console.error('[router] render failed', e);
      viewRoot.innerHTML = `<div class="card"><div class="empty">${'<div class="empty-title">视图加载失败</div>'}<div class="empty-desc">${String(e.message || e)}</div></div></div>`;
    }
  }

  window.addEventListener('hashchange', navigate);
  return {
    start() {
      if (!location.hash) location.replace(`#/${defaultRoute}`);
      else navigate();
    },
    go(name, query = '') {
      location.hash = `#/${name}${query ? `?${query}` : ''}`;
      if (current === name) navigate();
    },
    reload: navigate,
    get current() { return current; },
  };
}
