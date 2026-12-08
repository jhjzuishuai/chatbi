# -*- coding: utf-8 -*-
"""混合检索测试：BM25 打分、RRF 融合、策略切换与指标不退化。

这些用例锁住三件容易被改坏的事：
1. BM25 的 IDF 真的会压低泛词、抬高专有词；
2. RRF 只看名次，两路都靠前的文档必须排第一；
3. 切 retrieval=vector 时不能偷偷还在用混合（否则 A/B 对比就是假的）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.bm25 import BM25Index, rrf_fuse
from app.db import init_sample_db
from app.evaluate import evaluate_schema
from app.schema_store import SchemaStore

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db = tmp_path_factory.mktemp("hybrid") / "retail.db"
    init_sample_db(db)
    return SchemaStore(db, NOTES, dim=256, top_k=4, retrieval="hybrid")


# ---------------------------------------------------------------- BM25 单元
def test_bm25_prefers_exact_term():
    docs = [
        "数据表 orders 包含字段 id、amount、status",
        "数据表 stores 包含字段 id、name、city",
        "数据表 products 包含字段 id、name、price",
    ]
    hits = BM25Index(docs).search("stores 城市")
    assert hits and hits[0][0] == 1


def test_bm25_idf_downweights_common_word():
    # 「数据表」出现在每一篇里，IDF 低；「退款」只出现在第 3 篇
    docs = [
        "数据表 orders 的结构",
        "数据表 products 的结构",
        "数据表 refunds 的结构，包含退款原因",
    ]
    top = BM25Index(docs).search("数据表 退款")[0]
    assert top[0] == 2


def test_bm25_chinese_bigram_matches():
    docs = ["门店分布在哪些城市", "客户所在城市分布", "商品价格区间"]
    hits = BM25Index(docs).search("门店城市")
    assert hits and hits[0][0] == 0


def test_bm25_empty_inputs_are_safe():
    assert BM25Index([]).search("订单") == []
    index = BM25Index(["订单金额", "商品价格"])
    assert index.search("") == []
    assert len(index) == 2


# ---------------------------------------------------------------- RRF
def test_rrf_fuse_prefers_doc_ranked_high_by_both():
    # doc3 在两路都排第 1，其余文档名次分散 -> doc3 融合后第一
    fused = rrf_fuse([[3, 0, 1], [3, 1, 0]], k=60)
    assert fused[0][0] == 3
    assert [i for i, _ in fused] == [3, 0, 1]


def test_rrf_is_not_majority_vote():
    # RRF 的已知特性：1 名 + 3 名（1/61+1/63≈0.03227）会略高于两个 2 名
    # （2/62≈0.03226）。所以它不是「多数投票」，而是「名次倒数和」。
    fused = dict(rrf_fuse([[0, 1, 2], [2, 1, 0]], k=60))
    assert fused[0] > fused[1]


def test_rrf_fuse_ignores_score_scale():
    # 只传名次，所以「一路 3 条、另一路 1 条」也能正常融合
    fused = dict(rrf_fuse([[5], [7, 5]], k=60))
    assert fused[5] > fused[7]


# ---------------------------------------------------------------- 混合检索
def test_hybrid_returns_expected_shape(store):
    docs = store.retrieve("各城市有多少客户", k=4)
    assert len(docs) == 4
    assert all({"kind", "tables", "text"} <= set(d) for d in docs)
    # 混合检索会带 RRF 分数，且按分数降序
    scores = [d["score"] for d in docs]
    assert scores == sorted(scores, reverse=True)


def test_hybrid_recall_covers_all_tables(store):
    ev = evaluate_schema(store, k=4)
    assert ev["recall_at_k"] == 1.0


def test_hybrid_not_worse_than_vector(store):
    store.retrieval = "vector"
    vector_ev = evaluate_schema(store, k=4)
    store.retrieval = "hybrid"
    hybrid_ev = evaluate_schema(store, k=4)
    assert hybrid_ev["recall_at_k"] >= vector_ev["recall_at_k"]
    assert hybrid_ev["mrr"] >= vector_ev["mrr"]


def test_vector_mode_does_not_use_fusion(store):
    store.retrieval = "vector"
    try:
        docs = store.retrieve("门店分布在哪些城市", k=4)
        # 纯向量分支不写 score 字段；出现 score 说明还在走融合
        assert docs and all("score" not in d for d in docs)
    finally:
        store.retrieval = "hybrid"


def test_empty_store_retrieve_does_not_crash(tmp_path):
    db = tmp_path / "empty.db"
    # 只建表不插数据，结构仍可索引，但检索不应抛异常
    init_sample_db(db)
    store = SchemaStore(db, None, dim=64, top_k=4)
    docs = store.retrieve("随便问点什么", k=4)
    assert isinstance(docs, list)
