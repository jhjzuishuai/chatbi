# -*- coding: utf-8 -*-
"""ReAct Agent 与工具层测试：工具定义、护栏内建、offline 诚实降级。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime
from app.react_agent import ReactBIAgent
from app.tools import build_tools

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    base = tmp_path_factory.mktemp("react")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(mode="offline", db_path=db, history_path=base / "h.db",
                 schema_notes=NOTES, vector_path=base / "v.db",
                 vector_backend="memory")
    return BIRuntime(s)


@pytest.fixture()
def tools(runtime):
    return {t.name: t for t in build_tools(runtime)}


def test_tool_set_is_complete(tools):
    assert set(tools) == {
        "list_tables", "describe_table", "search_schema", "run_readonly_sql",
        "search_docs", "lookup_reference", "save_as_dataset",
    }
    assert all(t.description for t in tools.values())


def test_list_tables_returns_whitelist(tools, runtime):
    out = json.loads(tools["list_tables"].invoke({}))
    assert "orders" in out["tables"]
    assert out["namespace"] == runtime.namespace


def test_describe_table_and_unauthorized(tools):
    ok = json.loads(tools["describe_table"].invoke({"table": "orders"}))
    assert ok["rows"] == 12 and any(f["name"] == "amount" for f in ok["fields"])
    bad = json.loads(tools["describe_table"].invoke({"table": "salary_secrets"}))
    assert "error" in bad


def test_search_schema_uses_rag(tools):
    out = json.loads(tools["search_schema"].invoke({"query": "订单金额"}))
    assert out["documents"] and "orders" in str(out)


def test_search_schema_does_not_pin_k(tools, runtime, monkeypatch):
    """表级下 k 是「选几张表」：工具不许把 top_k=4 写死传进去。"""
    seen = {}
    real = runtime.schema.retrieve

    def spy(question, k=None):
        seen["k"] = k
        return real(question, k)

    monkeypatch.setattr(runtime.schema, "retrieve", spy)
    tools["search_schema"].invoke({"query": "订单金额"})
    assert seen["k"] is None


def test_run_readonly_sql_blocks_ddl(tools):
    out = json.loads(tools["run_readonly_sql"].invoke({"sql": "DROP TABLE orders"}))
    assert out["status"] == "blocked" and out["rows"] == []


def test_run_readonly_sql_blocks_unknown_table(tools):
    out = json.loads(tools["run_readonly_sql"].invoke({"sql": "SELECT * FROM secrets"}))
    assert out["status"] == "blocked" and "未授权" in out["reason"]


def test_run_readonly_sql_executes_safe_query(tools):
    out = json.loads(tools["run_readonly_sql"].invoke(
        {"sql": "SELECT COUNT(*) AS n FROM orders"}
    ))
    assert out["status"] == "ok" and out["rows"] == [{"n": 12}]
    assert "LIMIT" in out["sql"], "工具层强制补 LIMIT"


def test_offline_agent_reports_unavailable(runtime):
    agent = ReactBIAgent(runtime.settings, runtime)
    status = agent.status()
    assert status["available"] is False
    assert "BI_MODE=live" in status["reason"]
    assert len(status["tools"]) == 7


def test_offline_agent_chat_does_not_fake_trajectory(runtime):
    agent = ReactBIAgent(runtime.settings, runtime)
    out = agent.chat("有哪些表？")
    assert out["status"] == "unavailable"
    assert out["trajectory"] == [] and out["answer"] == ""
    assert out["reason"]
