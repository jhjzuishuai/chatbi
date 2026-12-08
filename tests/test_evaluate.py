# -*- coding: utf-8 -*-
"""评测与服务层测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.evaluate import evaluate_schema, evaluate_sql
from app.schema_store import SchemaStore
from app.service import ChatBIService

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    base = tmp_path_factory.mktemp("data")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline",
        db_path=db,
        history_path=base / "history.db",
        schema_notes=NOTES,
    )
    return ChatBIService(s)


def test_schema_evaluate_structure(service):
    r = evaluate_schema(service.runtime.schema, k=4)
    assert r["cases"] == 10 and r["k"] == 4
    assert 0.0 <= r["recall_at_k"] <= 1.0 and 0.0 <= r["mrr"] <= 1.0
    assert len(r["details"]) == 10


def test_schema_recall_reaches_threshold(service):
    assert evaluate_schema(service.runtime.schema, k=4)["recall_at_k"] >= 0.8


def test_end_to_end_evaluate_accuracy(service):
    r = evaluate_sql(service.runtime)
    assert r["cases"] == 8
    assert r["passed"] >= 7, r["details"]


def test_service_records_history_and_metrics(service):
    before = service.metrics()["queries"]
    r = service.ask("一共有多少订单？")
    assert r["trace_id"] and r["status"] == "ok"
    assert service.metrics()["queries"] == before + 1
    assert service.history(1)[0]["trace_id"] == r["trace_id"]


def test_service_export_csv(service):
    r = service.ask("各城市有多少客户")
    payload = service.export_csv(r["trace_id"])
    assert payload is not None
    filename, content = payload
    assert filename.endswith(".csv") and "城市" in content and "客户数" in content


def test_service_export_unknown_trace(service):
    assert service.export_csv("not-exist") is None


def test_service_schema_lists_tables(service):
    s = service.schema()
    assert "orders" in s["allowed_tables"] and s["indexed_documents"] > 5
