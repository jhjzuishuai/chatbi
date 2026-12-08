/* ============================================================
   store.js — 轻量全局状态 + 订阅
   ============================================================ */
const state = {
  route: 'overview',
  health: null,
  config: null,
  threadId: `web-${Math.random().toString(36).slice(2, 9)}`,
  useStream: true,
  useCache: true,
  followupMode: true,
  lastResult: null,
  lastQuestion: '',
  catalogKeyword: '',
};

const subs = new Set();

export const store = {
  get(key) {
    return key === undefined ? { ...state } : state[key];
  },
  set(patch) {
    Object.assign(state, patch);
    subs.forEach((fn) => fn({ ...state }));
  },
  subscribe(fn) {
    subs.add(fn);
    return () => subs.delete(fn);
  },
  newThread() {
    state.threadId = `web-${Math.random().toString(36).slice(2, 9)}`;
    subs.forEach((fn) => fn({ ...state }));
    return state.threadId;
  },
};
