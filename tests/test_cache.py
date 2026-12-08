# -*- coding: utf-8 -*-
"""查询缓存测试：TTL / LRU / 命中率 / 只缓存成功结果。"""
from __future__ import annotations

from app.cache import QueryCache, cacheable, strip_runtime_fields


def test_make_key_is_stable_and_normalizes():
    a = QueryCache.make_key("  一共有多少订单？  ", "offline", 4)
    b = QueryCache.make_key("一共有多少订单？", "offline", 4)
    c = QueryCache.make_key("一共有多少订单？", "live", 4)
    assert a == b and len(a) == 20
    assert a != c  # 模式不同必须区分，避免 live 结果被 offline 命中


def test_cache_key_covers_retrieval_config():
    """表级下 table_k / 字数变了必须换 key，否则会复用按旧预算生成的结果。"""
    q = "按月统计销售额"
    assert QueryCache.make_key(q, "live", "table:15:8000") != \
        QueryCache.make_key(q, "live", "table:4:8000")
    assert QueryCache.make_key(q, "live", "table:15:8000") != \
        QueryCache.make_key(q, "live", "doc:4")
    # 同配置必须稳定，否则缓存永远不命中
    assert QueryCache.make_key(q, "live", "table:15:8000") == \
        QueryCache.make_key(q, "live", "table:15:8000")


def test_get_set_and_stats():
    cache = QueryCache(ttl=60, max_size=8)
    key = cache.make_key("q1", "offline", 4)
    assert cache.get(key) is None
    cache.set(key, {"question": "q1", "status": "ok"})
    assert cache.get(key) == {"question": "q1", "status": "ok"}
    s = cache.stats()
    assert s["hits"] == 1 and s["misses"] == 1 and s["hit_rate"] == 0.5
    assert s["size"] == 1


def test_lru_evicts_oldest():
    cache = QueryCache(ttl=60, max_size=2)
    k1, k2, k3 = (cache.make_key(q, "offline", 4) for q in ("a", "b", "c"))
    cache.set(k1, {"q": "a"})
    cache.set(k2, {"q": "b"})
    cache.get(k1)  # 让 k1 变成最近使用
    cache.set(k3, {"q": "c"})
    assert cache.get(k1) == {"q": "a"}   # 仍在
    assert cache.get(k2) is None         # 被淘汰


def test_ttl_expiry_and_evict_expired(monkeypatch):
    import app.cache as cache_mod

    now = [1000.0]
    monkeypatch.setattr(cache_mod.time, "time", lambda: now[0])
    cache = QueryCache(ttl=5.0, max_size=8)
    k = cache.make_key("q", "offline", 4)
    cache.set(k, {"q": "q"})
    now[0] = 1010.0  # 推进 10 秒，超过 TTL
    assert cache.get(k) is None            # 惰性过期：读的时候剔除
    cache.set(k, {"q": "q"})              # created=1010
    now[0] = 1020.0
    assert cache.evict_expired() == 1     # 主动清理
    assert cache.stats()["size"] == 0


def test_clear_and_snapshot():
    cache = QueryCache(ttl=60, max_size=8)
    k = cache.make_key("q", "offline", 4)
    cache.set(k, {"question": "问题", "status": "ok"})
    snap = cache.snapshot()
    assert len(snap) == 1 and snap[0]["question"] == "问题"
    assert "age_seconds" in snap[0] and "key" in snap[0]
    cache.clear()
    assert cache.stats()["size"] == 0


def test_cacheable_only_success():
    assert cacheable({"status": "ok"}) is True
    assert cacheable({"status": "blocked"}) is False
    # 已命中过的结果不再二次写入，避免缓存套缓存
    assert cacheable({"status": "ok", "cached": True}) is False


def test_strip_runtime_fields():
    src = {
        "status": "ok", "answer": "答案", "trace_id": "t1",
        "cached": False, "elapsed_ms": 12.3,
        "trace": {"run_id": "r1", "backend": "local"},
    }
    out = strip_runtime_fields(src)
    assert out == {"status": "ok", "answer": "答案"}
    assert "trace_id" not in out and "elapsed_ms" not in out
    assert "trace" not in out  # 上一次问答的 run_id 不能跟着缓存发给下一次
    assert "trace_id" in src  # 不修改原字典
