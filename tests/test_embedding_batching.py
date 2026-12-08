# -*- coding: utf-8 -*-
"""Embedding 分批适配测试：针对百炼 text-embedding-v3 单次 ≤10 条的硬限制。

不发任何网络请求：用一个记录型 stub 替换底层 OpenAIEmbeddings，
只验证「切批是否正确、顺序是否保持、配置是否透传」。
真实 400 的回归由 test_live_stack.py 里的假端点模拟。
"""
from __future__ import annotations

from app.config import Settings
from app.embeddings import (
    DEFAULT_MAX_BATCH_SIZE,
    HashEmbeddings,
    OpenAICompatEmbeddings,
    build_embeddings,
)


class _StubImpl:
    """记录每次收到的文本批，返回可区分顺序的假向量。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(len(t))] for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float(len(text))]


def _make(batch_size: int = 10):
    emb = OpenAICompatEmbeddings(
        "text-embedding-v3", "http://127.0.0.1:1/v1", "sk-fake",
        batch_size=batch_size,
    )
    stub = _StubImpl()
    emb._impl = stub
    return emb, stub


def test_embed_documents_splits_into_batches_of_at_most_10():
    emb, stub = _make(10)
    texts = [f"doc-{i}" for i in range(23)]

    vectors = emb.embed_documents(texts)

    assert [len(c) for c in stub.calls] == [10, 10, 3], "23 条应切成 10/10/3 三批"
    assert len(vectors) == 23, "返回的向量数必须与输入一致"
    assert vectors == [[float(len(t))] for t in texts], "分批后顺序必须严格保持"
    assert sum(len(c) for c in stub.calls) == 23


def test_embed_documents_empty_does_not_call_model():
    emb, stub = _make()
    assert emb.embed_documents([]) == []
    assert stub.calls == [], "空输入不该产生任何 HTTP 请求"


def test_embed_query_stays_single_text():
    emb, stub = _make()
    vec = emb.embed_query("GMV 口径")
    assert vec == [float(len("GMV 口径"))]
    assert stub.calls == [], "查询走 embed_query，不进入批量逻辑"


def test_invalid_batch_size_is_clamped():
    for bad in (0, -3, None, "abc"):
        emb = OpenAICompatEmbeddings(
            "text-embedding-v3", "http://127.0.0.1:1/v1", "sk-fake", batch_size=bad
        )
        assert emb.batch_size >= 1, f"非法批大小 {bad!r} 必须兜底，否则 range 会崩溃"
    assert OpenAICompatEmbeddings(
        "text-embedding-v3", "http://127.0.0.1:1/v1", "sk-fake"
    ).batch_size == DEFAULT_MAX_BATCH_SIZE


def test_underlying_chunk_size_matches_batch_size():
    """双保险：底层 OpenAIEmbeddings 也不能一次收超过上限。"""
    emb = OpenAICompatEmbeddings(
        "text-embedding-v3", "http://127.0.0.1:1/v1", "sk-fake", batch_size=8
    )
    assert emb._impl.chunk_size == 8


def test_build_embeddings_propagates_batch_size_to_impl_and_meta():
    s = Settings(
        embedding_backend="openai",
        embedding_model="text-embedding-v3",
        embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        embedding_api_key="sk-fake-bailian",
        embedding_batch_size=4,
    )
    impl, meta = build_embeddings(s)
    assert isinstance(impl, OpenAICompatEmbeddings)
    assert impl.batch_size == 4
    assert meta["backend"] == "openai" and meta["batch_size"] == 4
    assert meta["semantic"] is True


def test_hash_backend_meta_explicitly_has_no_batch_limit():
    s = Settings(embedding_backend="hash", embedding_dim=64)
    impl, meta = build_embeddings(s)
    assert isinstance(impl, HashEmbeddings)
    assert meta["batch_size"] is None, "本地哈希没有批量上限，元信息要如实标注"
