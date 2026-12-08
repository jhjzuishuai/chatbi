# -*- coding: utf-8 -*-
"""查询缓存：TTL + LRU，避免重复问题反复走 LangGraph 与数据库。

命中率会暴露到 /cache 和系统指标页，是面试里「怎么降低 LLM 调用成本」的答案。
只缓存成功且未被拦截的结果；危险 SQL 永远重新校验，不进缓存。
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from typing import Any


class QueryCache:
    def __init__(self, ttl: float = 60.0, max_size: int = 128) -> None:
        self.ttl = float(ttl)
        self.max_size = int(max_size)
        self._data: "OrderedDict[str, tuple[float, dict]]" = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._lock = threading.Lock()

    @staticmethod
    def make_key(
        question: str, mode: str, retrieval: int | str, thread_id: str | None = None
    ) -> str:
        """retrieval 是「检索配置指纹」：文档级传 top_k，表级传 `table:15:8000`。

        只带 top_k 是不够的——表级下真正决定上下文的是「选几张表 + 多少字」，
        改了 table_k 却复用旧缓存，会拿到按旧表数生成的结果。
        """
        raw = f"{question.strip().lower()}|{mode}|{retrieval}|{thread_id or ''}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]

    def get(self, key: str) -> dict | None:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self._misses += 1
                return None
            created, value = entry
            if time.time() - created > self.ttl:
                self._data.pop(key, None)
                self._misses += 1
                return None
            self._data.move_to_end(key)
            self._hits += 1
            return dict(value)

    def set(self, key: str, value: dict) -> None:
        with self._lock:
            self._data[key] = (time.time(), dict(value))
            self._data.move_to_end(key)
            while len(self._data) > self.max_size:
                self._data.popitem(last=False)

    def evict_expired(self) -> int:
        """惰性清理之外，前端可主动触发；返回清理条数。"""
        now = time.time()
        with self._lock:
            keys = [k for k, (t, _) in self._data.items() if now - t > self.ttl]
            for k in keys:
                self._data.pop(k, None)
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def stats(self) -> dict:
        with self._lock:
            total = self._hits + self._misses
            return {
                "size": len(self._data),
                "max_size": self.max_size,
                "ttl_seconds": self.ttl,
                "hits": self._hits,
                "misses": self._misses,
                "hit_rate": round(self._hits / total, 4) if total else 0.0,
                "keys": list(self._data.keys())[:10],
            }

    def snapshot(self) -> list[dict]:
        """供前端展示缓存了哪些问题（不返回完整结果，避免响应过大）。"""
        now = time.time()
        with self._lock:
            return [
                {
                    "key": k,
                    "question": v.get("question", ""),
                    "status": v.get("status", ""),
                    "age_seconds": round(now - t, 1),
                }
                for k, (t, v) in list(self._data.items())[-10:]
            ]


def cacheable(result: dict) -> bool:
    """只允许成功结果进缓存；拦截结果必须每次重新校验。"""
    return result.get("status") == "ok" and not result.get("cached", False)


def strip_runtime_fields(result: dict) -> dict:
    """缓存里不存 trace_id / 时间戳 / trace 标识，避免把上一次的请求标识带给下一次。"""
    return {
        k: v for k, v in result.items()
        if k not in ("trace_id", "cached", "elapsed_ms", "trace")
    }
