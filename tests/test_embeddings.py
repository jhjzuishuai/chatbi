# -*- coding: utf-8 -*-
"""Embedding 层测试：哈希实现、工厂切换与元信息。"""
from __future__ import annotations

import pytest

from app.config import Settings
from app.embeddings import HashEmbeddings, build_embeddings, tokenize


def test_tokenize_mixes_words_and_cjk_bigram():
    tokens = tokenize("orders 订单金额 amount")
    assert "orders" in tokens and "amount" in tokens
    assert "订单" in tokens and "单金" in tokens and "金额" in tokens


def test_hash_embeddings_are_l2_normalized():
    emb = HashEmbeddings(32)
    vec = emb.embed_query("订单金额")
    assert len(vec) == 32
    assert abs(sum(v * v for v in vec) - 1.0) < 1e-6


def test_hash_embeddings_batch_and_deterministic():
    emb = HashEmbeddings(64)
    a = emb.embed_documents(["订单金额", "客户城市"])
    b = emb.embed_documents(["订单金额", "客户城市"])
    assert len(a) == 2 and all(len(v) == 64 for v in a)
    assert a == b, "同输入必须得到同向量，评测才可复现"


def test_hash_embeddings_are_not_semantic():
    """如实记录边界：同义表达在哈希向量上并不天然相近。"""
    emb = HashEmbeddings(256)
    v1 = emb.embed_query("上个月营收")
    v2 = emb.embed_query("上月卖了多少钱")
    dot = sum(x * y for x, y in zip(v1, v2))
    assert dot < 0.9, "哈希向量不具备语义泛化，仅共享字面 token"


def test_build_embeddings_defaults_to_hash_offline():
    s = Settings(mode="offline", embedding_backend="hash", embedding_dim=128)
    impl, meta = build_embeddings(s)
    assert isinstance(impl, HashEmbeddings)
    assert meta["backend"] == "hash" and meta["semantic"] is False
    assert meta["dim"] == 128


def test_build_embeddings_openai_without_key_falls_back_honestly():
    """配了 openai 却没填百炼 Key：不崩、不假装语义向量，明确写出降级原因。"""
    s = Settings(embedding_backend="openai", embedding_base_url=None,
                 embedding_api_key=None)
    impl, meta = build_embeddings(s)
    assert isinstance(impl, HashEmbeddings)
    assert meta["backend"] == "hash" and meta["semantic"] is False
    assert "BI_EMBEDDING_API_KEY" in meta["fallback_reason"]


def test_build_embeddings_openai_key_selects_semantic_backend():
    """填了 Key 才真正装配百炼语义向量（只构造对象，不发网络请求）。"""
    s = Settings(
        embedding_backend="openai",
        embedding_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        embedding_api_key="sk-fake-bailian",
    )
    impl, meta = build_embeddings(s)
    assert meta["backend"] == "openai" and meta["semantic"] is True
    assert not isinstance(impl, HashEmbeddings)
