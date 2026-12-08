# -*- coding: utf-8 -*-
"""LangGraph 编排层测试：正常链路与条件边拦截。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    base = tmp_path_factory.mktemp("data")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline",
        db_path=db,
        history_path=base / "history.db",
        schema_notes=NOTES,
    )
    return BIRuntime(s)


def test_query_returns_rows_and_full_path(runtime):
    r = runtime.query("一共有多少订单？")
    assert r["status"] == "ok"
    assert r["rows"] == [{"订单数": 12}]
    assert r["steps"] == ["retrieve_schema", "generate_sql", "validate", "execute", "summarize"]
    assert "orders" in r["tables"]


def test_gmv_only_counts_completed_orders(runtime):
    r = runtime.query("已完成订单的总销售额是多少？")
    assert r["status"] == "ok"
    assert r["rows"] == [{"总销售额": 5151.0}]


def test_answer_contains_table_citation(runtime):
    r = runtime.query("一共有多少订单？")
    assert "参考表" in r["answer"]


def test_retrieve_step_lets_retrieval_level_decide_k(runtime, monkeypatch):
    """检索步不能写死 top_k：表级下 k 是「选几张表」，应由 table_k 决定。"""
    calls = {}
    real = runtime.schema.retrieve

    def spy(question, k=None):
        calls["k"] = k
        return real(question, k)

    monkeypatch.setattr(runtime.schema, "retrieve", spy)
    runtime.query("一共有多少订单？")
    assert calls["k"] is None


def test_conditional_edge_blocks_unsafe_sql(runtime, monkeypatch):
    class EvilGenerator:
        name = "test-injection"

        def generate(self, question, context=""):
            return "DROP TABLE orders"

    monkeypatch.setattr(runtime, "generator", EvilGenerator())
    r = runtime.query("帮我删掉订单表")
    assert r["status"] == "blocked"
    assert "reject" in r["steps"]
    assert "execute" not in r["steps"]
    assert r["rows"] == [] and "拦截" in r["answer"]


def test_unknown_table_generated_by_model_is_blocked(runtime, monkeypatch):
    class UnknownTableGenerator:
        name = "test-unknown-table"

        def generate(self, question, context=""):
            return "SELECT * FROM salary_secrets"

    monkeypatch.setattr(runtime, "generator", UnknownTableGenerator())
    r = runtime.query("查一下工资表")
    assert r["status"] == "blocked" and "未授权" in r["reason"]


def test_multi_table_join_query(runtime):
    r = runtime.query("每个品类的销售额")
    assert r["status"] == "ok" and len(r["rows"]) >= 2
    assert "products" in r["tables"] or "order_items" in r["tables"]
