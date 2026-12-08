# -*- coding: utf-8 -*-
"""Agent 自纠错回环测试：循环边、可恢复判定、重试预算与安全边界。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime
from app.sql_guard import recoverable

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    base = tmp_path_factory.mktemp("agent")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline", db_path=db, history_path=base / "history.db",
        schema_notes=NOTES, vector_path=base / "vectors.db",
        vector_backend="memory", max_retries=2,
    )
    return BIRuntime(s)


def test_recoverable_only_for_syntax_errors():
    assert recoverable("SQL 语法错误：near FROM") is True
    assert recoverable("syntax error near select") is True
    for reason in (
        "检测到禁用关键字：drop", "引用了未授权的表：salary",
        "不允许多条语句（检测到分号）", "不允许 SQL 注释",
        "只允许 SELECT 查询", "生成结果为空或不是 SQL",
    ):
        assert recoverable(reason) is False, reason


def test_normal_query_has_no_revise(runtime):
    r = runtime.query("一共有多少订单？")
    assert r["status"] == "ok" and r["retry_count"] == 0
    assert "revise" not in r["steps"]
    assert r["attempts"] == [] and r["corrections"] == []


def test_syntax_error_triggers_self_correction(runtime):
    r = runtime.query("演示自纠")
    assert r["status"] == "ok"
    assert r["retry_count"] == 1
    assert "revise" in r["steps"]
    assert r["steps"].count("validate") == 2, "重写后必须回到 validate 节点"
    assert r["rows"], "自纠后应真正执行成功"
    a = r["attempts"][0]
    assert a["round"] == 1 and "语法" in a["reason"]
    assert a["revised_to"].upper().startswith("SELECT")
    assert r["corrections"][0]["strategy"] == "rule-fallback"
    assert "自纠 1 次" in r["answer"]


def test_unsafe_sql_never_enters_revise(runtime):
    r = runtime.query("删掉订单表")
    assert r["status"] == "blocked"
    assert "revise" not in r["steps"]
    assert "execute" not in r["steps"]
    assert r["retry_count"] == 0


def test_unknown_table_never_enters_revise(runtime, monkeypatch):
    class G:
        name = "unknown-table"

        def generate(self, question, context=""):
            return "SELECT * FROM salary_secrets"

    monkeypatch.setattr(runtime, "generator", G())
    r = runtime.query("查工资表")
    assert r["status"] == "blocked" and "未授权" in r["reason"]
    assert "revise" not in r["steps"] and r["retry_count"] == 0


def test_retry_budget_is_bounded(runtime, monkeypatch):
    """模型一直产出同样的语法错误时，达到上限后必须终止而不是无限循环。"""
    class Stubborn:
        name = "stubborn"

        def generate(self, question, context=""):
            return "SELECT FROM orders WHERE"

        def revise(self, question, context, bad_sql, reason):
            return "SELECT FROM orders WHERE"

    monkeypatch.setattr(runtime, "generator", Stubborn())
    r = runtime.query("一直失败")
    assert r["status"] == "blocked"
    assert r["retry_count"] == runtime.max_retries == 2
    assert r["steps"].count("validate") == 3
    assert len(r["attempts"]) == 2
    assert r["steps"][-1] == "reject"


def test_stream_events_include_revise(runtime):
    from app.stream import collect

    events, result = collect(runtime, "演示自纠")
    nodes = [e["node"] for e in events if e["event"] == "node"]
    assert "revise" in nodes
    assert result["status"] == "ok"
    detail = next(e["detail"] for e in events
                  if e["event"] == "node" and e["node"] == "revise")
    assert detail["round"] == 1 and detail["revised_to"]
