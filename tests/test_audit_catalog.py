# -*- coding: utf-8 -*-
"""安全审计与数据字典测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.audit import AuditLog, reason_label
from app.catalog import DataCatalog
from app.db import init_sample_db

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    base = tmp_path_factory.mktemp("data")
    db = base / "retail.db"
    init_sample_db(db)
    return DataCatalog(db, NOTES, [{"kind": "table", "tables": ["orders"], "text": "订单表"}])


def test_audit_classify_severity():
    assert AuditLog.classify("ddl statement") == "high"
    assert AuditLog.classify("unauthorized_table") == "medium"
    assert AuditLog.classify("syntax error") == "low"
    assert AuditLog.classify("") == "low"


def test_audit_record_recent_and_stats(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    log.record("删掉订单表", "DROP TABLE orders", "blocked", "ddl", trace_id="t1", source="api")
    log.record("查订单数", "SELECT COUNT(*) FROM orders", "ok", "", trace_id="t2")
    s = log.stats()
    assert s["total"] == 2 and s["blocked"] == 1 and s["allowed"] == 1
    assert s["block_rate"] == 0.5
    assert s["by_severity"].get("high") == 1
    assert len(s["by_day"]) >= 1
    blocked = log.recent(status="blocked")
    assert len(blocked) == 1 and blocked[0]["trace_id"] == "t1"
    assert blocked[0]["severity"] == "high"
    log.clear()
    assert log.stats()["total"] == 0


def test_reason_label_translates_and_falls_back():
    assert reason_label("not_select") == "非 SELECT 语句"
    assert reason_label("ddl") == "包含 DDL 语句"
    assert reason_label("") == "校验未通过"
    assert reason_label("some_unknown_reason") == "some_unknown_reason"


def test_catalog_tables_and_overview(catalog):
    tables = catalog.tables()
    names = {t["table"] for t in tables}
    assert {"orders", "order_items", "products", "customers", "stores"} <= names
    orders = next(t for t in tables if t["table"] == "orders")
    assert orders["row_count"] == 12
    assert any(f["name"] == "amount" and "GMV" in f["comment"] for f in orders["fields"])
    ov = catalog.overview()
    assert ov["table_count"] == 5
    assert ov["field_count"] > 10
    assert ov["indexed_documents"] == 1
    assert ov["business_notes"] >= 1


def test_catalog_search_by_field(catalog):
    hits = catalog.search("amount")
    assert hits and any("amount" in t["matched_fields"] for t in hits)
    assert catalog.search("") == catalog.tables()
    assert catalog.search("完全不存在的字段xyz") == []


def test_catalog_documents_notes_as_dict(catalog):
    docs = catalog.documents()
    assert len(docs) == 1 and docs[0]["index"] == 1 and docs[0]["tables"] == ["orders"]
    assert any("GMV" in n or "口径" in n for n in catalog.notes())
    d = catalog.as_dict()
    assert set(d) == {"overview", "tables", "documents", "notes"}
