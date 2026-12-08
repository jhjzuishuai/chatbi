# -*- coding: utf-8 -*-
"""节点级流式、参数扫描基准评测、可选鉴权测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.auth import APIKeyGuard
from app.benchmark import delta_table, run_one, sweep
from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime
from app.stream import collect, sse, state_to_result

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    base = tmp_path_factory.mktemp("data")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(mode="offline", db_path=db, history_path=base / "history.db", schema_notes=NOTES)
    return BIRuntime(s)


# ---------------------------------------------------------------- 流式
def test_state_to_result_ok_and_blocked(runtime):
    ok = state_to_result(
        {"question": "q", "valid": True, "steps": ["validate", "execute"],
         "sql": "SELECT 1", "answer": "a", "columns": ["c"], "rows": [{"c": 1}]},
        runtime,
    )
    assert ok["status"] == "ok" and ok["mode"] == "offline"
    blocked = state_to_result(
        {"question": "q", "valid": False, "steps": ["validate", "reject"], "reason": "ddl"},
        runtime,
    )
    assert blocked["status"] == "blocked" and blocked["reason"] == "ddl"


def test_collect_emits_start_nodes_and_done(runtime):
    events, result = collect(runtime, "一共有多少订单？")
    assert events[0]["event"] == "start" and events[-1]["event"] == "done"
    nodes = [e["node"] for e in events if e["event"] == "node"]
    assert nodes == ["retrieve_schema", "generate_sql", "validate", "execute", "summarize"]
    assert result["status"] == "ok" and result["rows"] == [{"订单数": 12}]
    assert result["elapsed_ms"] >= 0


def test_collect_blocked_path_has_no_execute(runtime, monkeypatch):
    class EvilGenerator:
        name = "test-injection"

        def generate(self, question, context=""):
            return "DROP TABLE orders"

    monkeypatch.setattr(runtime, "generator", EvilGenerator())
    events, result = collect(runtime, "删掉订单表")
    nodes = [e["node"] for e in events if e["event"] == "node"]
    assert result["status"] == "blocked"
    assert "reject" in nodes and "execute" not in nodes


def test_sse_frame_format():
    frame = sse({"event": "node", "title": "生成 SQL"})
    assert frame.startswith("data: ") and frame.endswith("\n\n")
    assert json.loads(frame[6:])["title"] == "生成 SQL"
    assert "\\u751f" not in frame  # ensure_ascii=False，中文不转义


# ---------------------------------------------------------------- 基准评测
def test_run_one_returns_metrics(tmp_path):
    db = tmp_path / "retail.db"
    init_sample_db(db)
    r = run_one(db, NOTES, 4, 256, k=4)
    assert r["top_k"] == 4 and r["dim"] == 256 and r["label"] == "k=4 / d=256"
    assert 0.0 <= r["recall_at_k"] <= 1.0 and 0.0 <= r["mrr"] <= 1.0
    assert r["indexed_documents"] > 5 and r["build_ms"] >= 0 and r["eval_ms"] >= 0


def test_sweep_ranks_and_explains(tmp_path):
    db = tmp_path / "retail.db"
    init_sample_db(db)
    result = sweep(db, NOTES, grid=[(2, 64), (4, 256)], k=4)
    assert len(result["results"]) == 2 and result["cases"] == 10
    assert result["baseline"]["top_k"] == 4 and result["baseline"]["dim"] == 256
    assert 0.0 <= result["best"]["recall_at_k"] <= 1.0
    assert "Recall@4" in result["conclusion"] and "默认" in result["conclusion"]
    deltas = delta_table(result)
    assert len(deltas) == 2 and all("recall_delta" in d for d in deltas)


# ---------------------------------------------------------------- 鉴权
def test_guard_disabled_by_default():
    g = APIKeyGuard(False, None)
    assert g.status() == {"enabled": False, "header": "X-API-Key"}
    g.check(None)  # 不抛异常
    g.check("anything")


def test_guard_enabled_rejects_wrong_key():
    g = APIKeyGuard(True, "secret")
    assert g.status()["enabled"] is True
    g.check("secret")
    with pytest.raises(HTTPException) as exc:
        g.check("wrong")
    assert exc.value.status_code == 401
    with pytest.raises(HTTPException):
        g.check(None)
