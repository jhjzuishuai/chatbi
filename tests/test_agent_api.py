# -*- coding: utf-8 -*-
"""Agent 工程能力的 HTTP 层：确认回执、待确认列表、轨迹评测、长期记忆。

这些接口是前端「Agent 实验室」和集成方真正会调的，用 TestClient 打一遍，
保证 offline 下也给出诚实响应（不是 500，也不是编造的数据）。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import app

client = TestClient(app)


def test_memory_api_roundtrip():
    tid = "api-memory-demo"
    empty = client.get(f"/memory/{tid}").json()
    assert empty["thread_id"] == tid and empty["preferences"] == []

    written = client.post(f"/memory/{tid}", json={"key": "金额单位", "value": "万元"}).json()
    assert written["value"] == "万元"

    snap = client.get(f"/memory/{tid}").json()
    assert snap["preferences"][0]["key"] == "金额单位"
    assert "金额单位：万元" in snap["prompt_block"]


def test_memory_api_rejects_empty_value():
    # 空 key 在 Pydantic 层就被拦住（422）；服务层的 ValueError -> 400 由 test_hitl 覆盖
    r = client.post("/memory/api-bad", json={"key": "", "value": "x"})
    assert r.status_code == 422


def test_agent_eval_reports_unavailable_offline():
    """offline 没有模型：如实说不可用，而不是把 8 条用例算成 0 分。"""
    r = client.post("/evaluate/agent").json()
    assert r["available"] is False
    assert "tool_selection_accuracy" not in r
    assert r["reason"]


def test_agent_pending_is_empty_by_default():
    r = client.get("/agent/pending?thread_id=nobody").json()
    assert r["items"] == []


def test_agent_resume_without_pause_is_honest():
    r = client.post("/agent/resume", json={"thread_id": "no-such-thread", "approved": True})
    assert r.status_code == 200
    assert r.json()["status"] in ("unavailable", "no_answer")


def test_openapi_lists_agent_capabilities():
    paths = [e["path"] for e in client.get("/openapi-summary").json()["endpoints"]]
    for p in ("/agent/resume", "/agent/pending", "/evaluate/agent", "/memory/{thread_id}"):
        assert p in paths


def test_agent_evaluate_isolates_threads(monkeypatch):
    """8 条用例必须各自独立会话：共用一个 thread 会让后一问「记得」前文，轮次全错。"""
    from app.api import service

    seen: list[str] = []

    def fake_chat(question: str, thread_id: str) -> dict:
        seen.append(thread_id)
        return {"status": "ok", "trajectory": [], "answer": ""}

    monkeypatch.setattr(service.react, "chat", fake_chat)
    out = service.agent_evaluate()
    assert out["cases"] == len(seen) == 8
    assert len(set(seen)) == len(seen), "thread_id 不能重复"
    assert all(t.startswith("eval-") for t in seen)
