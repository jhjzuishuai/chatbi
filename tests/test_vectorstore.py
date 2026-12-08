# -*- coding: utf-8 -*-
"""持久化向量库测试：增删查、namespace 隔离、跨进程持久化、工厂后端切换。"""
from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.documents import Document

from app.config import Settings
from app.embeddings import HashEmbeddings
from app.vectorstore import SQLiteVectorStore, _cosine, build_vectorstore


@pytest.fixture()
def emb():
    return HashEmbeddings(64)


def test_cosine_basic_cases():
    assert abs(_cosine([1.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-9
    assert abs(_cosine([1.0, 0.0], [0.0, 1.0])) < 1e-9
    assert _cosine([], [1.0]) == 0.0
    # 未归一化的向量也能正确算余弦
    assert abs(_cosine([2.0, 0.0], [1.0, 0.0]) - 1.0) < 1e-9


def test_add_and_similarity_search(tmp_path: Path, emb):
    store = SQLiteVectorStore(tmp_path / "v.db", emb, namespace="ns1")
    store.add_texts(
        ["orders 订单表 amount 金额", "customers 客户表 city 城市"],
        metadatas=[{"tables": "orders"}, {"tables": "customers"}],
    )
    assert store.count() == 2
    docs = store.similarity_search("订单金额", k=1)
    assert len(docs) == 1 and docs[0].metadata["tables"] == "orders"


def test_namespace_isolation(tmp_path: Path, emb):
    path = tmp_path / "v.db"
    a = SQLiteVectorStore(path, emb, namespace="ds_a")
    b = SQLiteVectorStore(path, emb, namespace="ds_b")
    a.add_texts(["订单表 orders"], [{"tables": "orders"}])
    b.add_texts(["客户表 customers"], [{"tables": "customers"}])
    assert a.count() == 1 and b.count() == 1
    assert a.similarity_search("订单", k=1)[0].metadata["tables"] == "orders"
    assert b.similarity_search("订单", k=1)[0].metadata["tables"] == "customers"
    assert set(a.namespaces()) == {"ds_a", "ds_b"}


def test_delete_namespace_only_affects_itself(tmp_path: Path, emb):
    path = tmp_path / "v.db"
    a = SQLiteVectorStore(path, emb, namespace="ds_a")
    a.add_texts(["orders 订单表"], [{"tables": "orders"}])
    b = SQLiteVectorStore(path, emb, namespace="ds_b")
    b.add_texts(["customers 客户表"], [{"tables": "customers"}])
    assert a.delete_namespace("ds_a") == 1
    assert a.count() == 0 and b.count() == 1


def test_persists_across_reopen(tmp_path: Path, emb):
    path = tmp_path / "v.db"
    s1 = SQLiteVectorStore(path, emb, namespace="persist")
    s1.add_texts(["orders 订单表 amount"], [{"tables": "orders"}])
    s1.close()
    s2 = SQLiteVectorStore(path, emb, namespace="persist")
    assert s2.count() == 1, "持久化向量库重开后数据仍在"
    assert s2.similarity_search("订单金额", k=1)[0].metadata["tables"] == "orders"
    s2.close()


def test_similarity_search_with_score(tmp_path: Path, emb):
    store = SQLiteVectorStore(tmp_path / "v.db", emb, namespace="ns")
    store.add_texts(["orders 订单表", "stores 门店表"],
                    [{"tables": "orders"}, {"tables": "stores"}])
    pairs = store.similarity_search_with_score("订单", k=2)
    assert len(pairs) == 2
    assert all(-1.0 <= score <= 1.0 for _, score in pairs)
    assert pairs[0][1] >= pairs[1][1], "必须按相似度降序"


def test_from_texts_classmethod(tmp_path: Path, emb):
    store = SQLiteVectorStore.from_texts(
        ["orders 订单表", "products 商品表"], emb,
        metadatas=[{"tables": "orders"}, {"tables": "products"}],
        path=tmp_path / "v.db", namespace="from_texts",
    )
    assert store.count() == 2
    store.close()


def test_build_vectorstore_switches_backends(tmp_path: Path, emb):
    s_mem = Settings(vector_backend="memory")
    mem, meta_mem = build_vectorstore(s_mem, emb, "ns")
    assert meta_mem["backend"] == "memory" and meta_mem["persistent"] is False
    assert mem.__class__.__name__ == "InMemoryVectorStore"

    s_db = Settings(vector_backend="sqlite", vector_path=tmp_path / "v.db")
    db, meta_db = build_vectorstore(s_db, emb, "ns")
    assert meta_db["backend"] == "sqlite" and meta_db["persistent"] is True
    assert isinstance(db, SQLiteVectorStore)
    db.close()


def test_document_metadata_roundtrip(tmp_path: Path, emb):
    store = SQLiteVectorStore(tmp_path / "v.db", emb, namespace="ns")
    store.add_documents([Document(page_content="text", metadata={"kind": "schema",
                                                                 "tables": "orders"})])
    got = store.similarity_search("text", k=1)[0]
    assert got.metadata == {"kind": "schema", "tables": "orders"}
    store.close()
