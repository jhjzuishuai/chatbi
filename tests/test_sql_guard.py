# -*- coding: utf-8 -*-
"""SQL 安全闸门测试：所有大模型输出都不可信。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.db import init_sample_db
from app.sql_guard import (
    clean_sql,
    execute_readonly,
    extract_tables,
    syntax_check,
    validate_sql,
)

TABLES = {"orders", "order_items", "products", "customers", "stores"}


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    p = tmp_path_factory.mktemp("data") / "retail.db"
    init_sample_db(p)
    return p


def test_valid_select_passes_and_gets_limit():
    ok, reason, sql = validate_sql("SELECT COUNT(*) FROM orders", TABLES, 200)
    assert ok and reason == "ok" and "LIMIT 200" in sql


def test_existing_limit_is_preserved():
    ok, _, sql = validate_sql("SELECT * FROM orders LIMIT 5", TABLES, 200)
    assert ok and sql.endswith("LIMIT 5")


def test_markdown_fence_is_cleaned():
    assert clean_sql("```sql\nSELECT 1 FROM orders;\n```") == "SELECT 1 FROM orders"


@pytest.mark.parametrize("sql", [
    "DROP TABLE orders",
    "DELETE FROM orders",
    "UPDATE orders SET amount=0",
    "INSERT INTO orders VALUES (1,2)",
    "SELECT 1; DROP TABLE orders",
    "SELECT * FROM orders -- comment",
    "SELECT * FROM orders /* x */",
    "SELECT * FROM secret_table",
    "PRAGMA table_info(orders)",
    "SELECT load_extension('x')",
])
def test_unsafe_sql_is_rejected(sql):
    ok, reason, _ = validate_sql(sql, TABLES, 200)
    assert not ok, f"should be blocked: {sql}"
    assert reason


def test_empty_sql_is_rejected():
    ok, _, _ = validate_sql("", TABLES, 200)
    assert not ok


def test_extract_tables_from_join():
    sql = "SELECT * FROM orders o JOIN customers c ON o.customer_id=c.id"
    assert extract_tables(sql) == {"orders", "customers"}


def test_syntax_check_detects_bad_sql(db):
    ok, reason = syntax_check("SELECT no_such_column FROM orders", db)
    assert not ok and "语法错误" in reason


def test_execute_readonly_returns_dict_rows(db):
    cols, rows = execute_readonly("SELECT COUNT(*) AS n FROM orders", db, row_limit=10)
    assert cols == ["n"] and rows == [{"n": 12}]


def test_readonly_connection_rejects_write(db):
    import sqlite3

    from app.db import readonly_connection

    conn = readonly_connection(db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM orders")
    finally:
        conn.close()
