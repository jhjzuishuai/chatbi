# -*- coding: utf-8 -*-
"""Schema RAG 层测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.db import init_sample_db
from app.schema_store import HashEmbeddings, SchemaStore, tokenize

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db = tmp_path_factory.mktemp("data") / "retail.db"
    init_sample_db(db)
    return SchemaStore(db, NOTES, dim=256, top_k=4)


def test_tokenize_includes_cjk_bigram():
    tokens = tokenize("订单金额")
    assert "订单" in tokens and "单金" in tokens and "金额" in tokens


def test_tokenize_mixes_english_and_chinese():
    tokens = tokenize("orders 订单 amount 金额")
    assert "orders" in tokens and "amount" in tokens and "订单" in tokens


def test_embeddings_are_l2_normalized():
    vec = HashEmbeddings(64).embed_query("orders amount 订单金额")
    assert abs(sum(v * v for v in vec) - 1.0) < 1e-6


def test_embed_documents_batch_shape():
    emb = HashEmbeddings(32)
    out = emb.embed_documents(["a", "b", "c"])
    assert len(out) == 3 and all(len(v) == 32 for v in out)


def test_schema_index_covers_all_tables(store):
    assert {"orders", "order_items", "products", "customers", "stores"} <= set(store.tables)


def test_schema_index_includes_business_notes(store):
    assert len(store) > 5
    docs = store.retrieve("客单价怎么计算")
    assert any("客单价" in d["text"] for d in docs)


def test_retrieve_orders_question(store):
    docs = store.retrieve("一共有多少订单", k=4)
    tables = [t for d in docs for t in d["tables"]]
    assert "orders" in tables


def test_context_is_readable(store):
    docs = store.retrieve("销售额")
    ctx = SchemaStore.context(docs)
    assert "[1]" in ctx and len(ctx) > 20
