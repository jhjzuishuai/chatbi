# -*- coding: utf-8 -*-
"""服务层新增能力 + 全部 HTTP 接口冒烟测试。

用真实 FastAPI TestClient 打一遍，保证前端拿到的每个接口都可用；
所有临时文件由 pytest basetemp 落在项目内 .pytest_tmp/。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.api import app

client = TestClient(app)


# ---------------------------------------------------------------- 元数据与页面
def test_health_and_config():
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["version"] == "0.3.0"
    assert "orders" in h["tables"] and h["schema_documents"] > 5
    c = client.get("/config").json()
    assert "settings" in c and c["auth"]["header"] == "X-API-Key"


def test_index_page_and_static_assets():
    r = client.get("/")
    assert r.status_code == 200 and b"/static/js/app.js" in r.content
    for path in (
        "/static/css/tokens.css", "/static/css/layout.css",
        "/static/css/components.css", "/static/css/views.css",
        "/static/js/app.js", "/static/js/core.js", "/static/js/api.js",
        "/static/js/store.js", "/static/js/router.js", "/static/js/charts.js",
        "/static/js/components.js",
        "/static/js/views/overview.js", "/static/js/views/chat.js",
        "/static/js/views/schema.js", "/static/js/views/history.js",
        "/static/js/views/evaluation.js", "/static/js/views/audit.js",
        "/static/js/views/settings.js",
    ):
        assert client.get(path).status_code == 200, path


# ---------------------------------------------------------------- 问答主链路
def test_query_returns_chart_citation_and_trace():
    r = client.post("/query", json={"question": "一共有多少订单？"}).json()
    assert r["status"] == "ok"
    assert r["chart"]["type"] in ("metric", "bar", "pie", "line", "table", "empty")
    assert r["trace_id"] and "参考表" in r["answer"]
    assert r["cached"] is False and "reason_label" in r


def test_query_cache_hit_on_repeat():
    client.delete("/cache")
    q = {"question": "已完成订单的总销售额是多少？"}
    first = client.post("/query", json=q).json()
    second = client.post("/query", json=q).json()
    assert first["cached"] is False and second["cached"] is True
    assert second["rows"] == first["rows"]  # 命中不重跑图，但结果一致
    assert client.get("/cache").json()["stats"]["hits"] >= 1


def test_query_followup_rewrite_and_conversation():
    tid = "api-test-thread"
    client.delete(f"/conversation/{tid}")
    client.post("/query", json={"question": "一共有多少订单？", "thread_id": tid})
    r = client.post("/query", json={"question": "那按月呢", "thread_id": tid}).json()
    assert r["followup"] is True
    conv = client.get(f"/conversation/{tid}").json()
    assert len(conv["turns"]) == 2 and conv["context"]
    assert {"thread_id": tid} in client.get("/conversations").json()["items"] or any(
        x["thread_id"] == tid for x in client.get("/conversations").json()["items"]
    )


def test_query_validation_rejects_empty_question():
    assert client.post("/query", json={"question": ""}).status_code == 422


# ---------------------------------------------------------------- SSE 流式
def test_stream_emits_node_frames():
    r = client.post("/chat/stream", json={"question": "每个品类的销售额"})
    assert r.status_code == 200 and "text/event-stream" in r.headers["content-type"]
    frames = [ln[6:] for ln in r.text.splitlines() if ln.startswith("data: ")]
    events = [json.loads(f) for f in frames]
    assert events[0]["event"] == "start" and events[-1]["event"] == "done"
    assert "generate_sql" in [e.get("node") for e in events]
    assert events[-1]["result"]["status"] == "ok"


def test_result_of_and_export_csv():
    r = client.post("/query", json={"question": "一共有多少订单？"}).json()
    detail = client.get(f"/result/{r['trace_id']}").json()
    assert detail["record"]["trace_id"] == r["trace_id"]
    assert detail["chart"]["type"] in ("metric", "bar", "pie", "line", "table", "empty")
    csv = client.get(f"/export/{r['trace_id']}")
    assert csv.status_code == 200 and "text/csv" in csv.headers["content-type"]
    assert "订单数" in csv.text
    assert client.get("/result/not-exist").status_code == 404
    assert client.get("/export/not-exist").status_code == 404


# ---------------------------------------------------------------- 浏览 / 评测
def test_browse_endpoints():
    assert client.get("/history").json()["items"] is not None
    assert "orders" in client.get("/schema").json()["allowed_tables"]
    cat = client.get("/catalog").json()
    assert cat["overview"]["table_count"] == 5 and cat["tables"]
    assert client.get("/catalog", params={"keyword": "amount"}).json()["keyword"] == "amount"
    m = client.get("/metrics").json()
    assert "queries" in m and "cache" in m and "audit_events" in m
    assert "stats" in client.get("/cache").json()
    a = client.get("/audit").json()
    assert "stats" in a and "events" in a
    assert client.delete("/cache").json()["cleared"] is True


def test_evaluate_and_benchmark():
    e = client.post("/evaluate", params={"k": 4}).json()
    assert e["schema_retrieval"]["recall_at_k"] >= 0.8
    assert e["end_to_end"]["passed"] >= 7
    b = client.get("/benchmark").json()
    assert len(b["results"]) >= 2 and "conclusion" in b and "best" in b


def test_openapi_summary_lists_endpoints():
    s = client.get("/openapi-summary").json()
    paths = {e["path"] for e in s["endpoints"]}
    assert {"/query", "/chat/stream", "/catalog", "/audit", "/benchmark"} <= paths
    assert s["total"] >= 20
