# -*- coding: utf-8 -*-
"""新增 HTTP 接口测试：数据集生命周期、RAG 后端、Agent 与 embedding 对比。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import app, service

CSV = (
    "month,store,revenue,orders\n"
    "2026-01,北京,12000,35\n"
    "2026-01,上海,9800,28\n"
    "2026-02,北京,15000,42\n"
)


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def imported(client):
    """导入一个临时数据集，测试结束后删除并恢复内置库。"""
    r = client.post("/datasets", json={
        "name": "接口测试数据集", "format": "csv", "table": "store_metrics",
        "content": CSV, "notes": "revenue 为月度营收（元）。",
    })
    assert r.status_code == 200, r.text
    data = r.json()
    yield client, data
    client.delete(f"/datasets/{data['id']}")
    client.post("/datasets/builtin/activate")


def test_health_reports_dataset_and_rag_backend(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["version"] == "0.3.0"
    # 后端由 BI_VECTOR_BACKEND 决定，三个实现都算合法；断言只保证「有明确后端且可持久化」
    assert "dataset" in h and h["rag_backend"]["vectorstore"]["backend"] in (
        "sqlite", "memory", "chroma"
    )
    assert h["agent_mode"] in ("workflow", "react")


def test_datasets_list_has_builtin(client):
    d = client.get("/datasets").json()
    assert any(x["id"] == "builtin" for x in d["items"])
    assert d["max_rows"] >= 1 and "current" in d


def test_import_activates_and_rebuilds_index(imported):
    client, meta = imported
    assert meta["rows"] == 3 and meta["activated"] is True
    assert meta["tables"] == ["store_metrics"]
    assert meta["indexed_documents"] >= 2
    assert client.get("/health").json()["dataset"] == meta["id"]
    assert "orders" not in client.get("/schema").json()["allowed_tables"]


def test_query_on_imported_dataset_uses_generic_sql(imported):
    client, _ = imported
    r = client.post("/query", json={"question": "数据概况"}).json()
    assert r["status"] == "ok", r
    assert "store_metrics" in r["sql"]
    assert len(r["rows"]) == 3


def test_update_notes_rebuilds_rag_index(imported):
    client, meta = imported
    r = client.post(f"/datasets/{meta['id']}/notes", json={
        "notes": "## 口径 A\nrevenue 是月度营收。\n\n## 口径 B\norders 是月订单数。",
    })
    assert r.status_code == 200
    assert r.json()["indexed_documents"] >= 3
    docs = client.get("/rag").json()["documents_indexed"]
    assert any("口径 B" in d["text"] for d in docs)


def test_activate_builtin_restores_orders(imported):
    client, _ = imported
    r = client.post("/datasets/builtin/activate").json()
    assert r["active"] == "builtin"
    q = client.post("/query", json={"question": "一共有多少订单？"}).json()
    assert q["status"] == "ok" and q["rows"] == [{"订单数": 12}]


def test_import_rejects_invalid_payload(client):
    assert client.post("/datasets", json={"name": "x", "format": "csv",
                                        "content": CSV, "table": "a;DROP"}).status_code == 400
    assert client.post("/datasets", json={"name": "x", "format": "xml",
                                        "content": CSV}).status_code == 422


def test_dataset_detail_and_404(client):
    assert client.get("/datasets/builtin").status_code == 200
    assert client.get("/datasets/not-exist").status_code == 404


def test_rag_view_has_backend_and_scored_sample(client):
    r = client.get("/rag").json()
    assert r["documents"] >= 5 and r["sample"]
    assert all("score" in d for d in r["sample"])
    assert r["backend"]["embedding"]["backend"] in ("hash", "openai")


def test_evaluate_embeddings_returns_comparable_variants(client):
    r = client.post("/evaluate/embeddings?k=4").json()
    assert r["cases"] == 10 and len(r["variants"]) == 4
    assert r["current"]["current"] is True
    assert all(0 <= v["recall_at_k"] <= 1 for v in r["variants"])


def test_agent_status_and_offline_chat(client):
    s = client.get("/agent/status").json()
    # 7 个工具：4 个数据类 + search_docs + lookup_reference + save_as_dataset
    assert len(s["tools"]) == 7 and "dataset" in s
    assert s["hitl"] is True
    r = client.post("/agent/chat", json={"question": "有哪些表？"}).json()
    assert r["status"] == "unavailable" and r["trajectory"] == []


def test_self_correction_exposed_via_query(client):
    r = client.post("/query", json={"question": "演示自纠"}).json()
    assert r["status"] == "ok"
    assert r["retry_count"] >= 1 and r["attempts"]
    assert "revise" in r["steps"]


def test_openapi_summary_includes_new_endpoints(client):
    paths = [e["path"] for e in client.get("/openapi-summary").json()["endpoints"]]
    for p in ("/datasets", "/rag", "/agent/status", "/agent/chat",
              "/evaluate/embeddings"):
        assert p in paths
