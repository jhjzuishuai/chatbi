# -*- coding: utf-8 -*-
"""数据源抽象层测试：SQLite 实现的结构反射、关系探测与文档生成。

MySQL 实现需要真库，CI 里不跑；但两者共用同一套关系/文档逻辑，
所以这里用本地临时 SQLite 库锁住行为（一对多、INNER JOIN 丢行、同名金额字段）。
"""
from __future__ import annotations

import sqlite3

import pytest

from app.datasource import (
    SQLiteSource,
    build_source,
    is_metric_column,
)


@pytest.fixture()
def shop_db(tmp_path):
    """最小业务库：客户 -> 订单 -> 明细，商品独立；故意让部分订单没有明细。"""
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT, city TEXT);
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY, customer_id INTEGER, amount REAL, status TEXT
        );
        CREATE TABLE order_items (
            id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER,
            amount REAL, qty INTEGER
        );
        CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT, price REAL);
        """
    )
    conn.executemany("INSERT INTO customers VALUES (?,?,?)", [
        (1, "张三", "北京"), (2, "李四", "上海"), (3, "王五", "广州"),
    ])
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?)", [
        (1, 1, 100.0, "paid"), (2, 1, 200.0, "paid"), (3, 2, 300.0, "paid"),
        (4, 3, 400.0, "paid"), (5, 3, 500.0, "paid"),   # 5 号订单没有明细
    ])
    conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?)", [
        (1, 1, 1, 60.0, 2), (2, 1, 2, 40.0, 1),
        (3, 2, 1, 200.0, 3), (4, 4, 2, 400.0, 1),
    ])
    conn.executemany("INSERT INTO products VALUES (?,?,?)", [
        (1, "苹果", 30.0), (2, "梨", 40.0),
    ])
    conn.commit()
    conn.close()
    return path


def test_tables_and_columns(shop_db):
    src = SQLiteSource(shop_db)
    assert src.kind == "sqlite"
    assert src.tables() == ["customers", "order_items", "orders", "products"]
    cols = src.columns("orders")
    assert [c.name for c in cols] == ["id", "customer_id", "amount", "status"]
    pk = [c.name for c in cols if c.pk]
    assert pk == ["id"]
    assert src.row_count("orders") == 5


def test_relations_inferred_and_measured(shop_db):
    src = SQLiteSource(shop_db)
    rels = src.relations()
    pairs = {(r.parent, r.child, r.child_col) for r in rels}
    assert ("customers", "orders", "customer_id") in pairs
    assert ("orders", "order_items", "order_id") in pairs
    assert ("products", "order_items", "product_id") in pairs

    # 订单 -> 明细是一对多：4 条明细只覆盖 3 个订单（5 号订单没有明细）
    order_rel = next(r for r in rels if r.child == "order_items")
    assert order_rel.one_to_many is True
    assert order_rel.parent_total == 5
    assert order_rel.covered_parents == 3
    assert 1.3 < order_rel.avg_children < 1.4
    assert order_rel.coverage < 1

    # 关系描述要能读出「丢行」这个关键信息
    assert "一对多" in order_rel.describe()
    assert "丢掉" in order_rel.describe()


def test_schema_document_includes_relations(shop_db):
    src = SQLiteSource(shop_db)
    rels = src.relations()
    by_table = src.relations_by_table(rels)
    doc = src.schema_document("orders", src.columns("orders"), by_table.get("orders"))
    assert "orders" in doc and "customer_id" in doc
    assert "一对一" in doc or "一对多" in doc or "多对一" in doc
    # 字段名在文档里出现两次（提升检索命中），这是刻意设计
    assert doc.count("orders") >= 2


def test_money_fields_finds_same_name_across_tables(shop_db):
    src = SQLiteSource(shop_db)
    groups = src.money_fields()
    assert "amount" in groups
    tables = {t for t, _ in groups["amount"]}
    assert {"orders", "order_items"} <= tables
    doc = src.money_document(groups)
    assert "orders.amount" in doc and "不能相加" in doc


def test_relation_document_has_grain_rule(shop_db):
    src = SQLiteSource(shop_db)
    doc = src.relation_document(src.relations())
    assert "一对多" in doc
    assert "SUM" in doc and "重复" in doc


def test_execute_and_syntax_check(shop_db):
    src = SQLiteSource(shop_db)
    cols, rows = src.execute(
        "SELECT status, SUM(amount) AS total FROM orders GROUP BY status", limit=10
    )
    assert cols == ["status", "total"]
    assert rows[0]["total"] == pytest.approx(1500.0)

    cols, rows = src.execute("SELECT id FROM orders ORDER BY id", limit=2)
    assert len(rows) == 2, "行数上限必须生效"

    assert src.syntax_check("SELECT * FROM orders")[0] is True
    ok, reason = src.syntax_check("SELECT FROM orders WHERE")
    assert ok is False and "语法" in reason

    with pytest.raises(Exception):
        src.execute("DELETE FROM orders", limit=10)


def test_label_and_fingerprint(shop_db):
    src = SQLiteSource(shop_db)
    assert src.kind == "sqlite" and src.dialect == "sqlite"
    assert "shop.db" in src.label
    assert src.fingerprint().startswith("sqlite:")
    assert src.row_count("order_items") == 4
    # 行数会被缓存，重复调用不再查库
    assert src.__dict__["_row_count_cache"]["order_items"] == 4


def test_build_source_dispatch(shop_db):
    spec = {"type": "sqlite", "db_path": str(shop_db), "notes_path": ""}
    src = build_source(spec)
    assert isinstance(src, SQLiteSource)
    assert src.db_path.resolve() == shop_db.resolve()


def test_is_metric_column_excludes_ids():
    assert is_metric_column("amount") is True
    assert is_metric_column("unit_price") is True
    assert is_metric_column("qty") is True
    # 外键不能被当成指标，否则会在关系文档里产生噪音
    assert is_metric_column("customer_id") is False
    assert is_metric_column("country_id") is False
    assert is_metric_column("name") is False
