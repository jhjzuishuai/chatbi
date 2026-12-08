# -*- coding: utf-8 -*-
"""聚合口径风险检测测试：一对多 JOIN 重复求和 / INNER JOIN 丢行 / 同名字段歧义。

这是「不报错但答错」那类问题的唯一防线，所以每条规则都单独锁一个用例。
"""
from __future__ import annotations

import sqlite3

import pytest

from app.datasource import SQLiteSource
from app.sql_risk import analyze_sql


@pytest.fixture()
def src(tmp_path):
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE orders (id INTEGER PRIMARY KEY, amount REAL, status TEXT);
        CREATE TABLE order_items (
            id INTEGER PRIMARY KEY, order_id INTEGER, amount REAL
        );
        """
    )
    # 5 张订单，其中 2 张没有明细 -> INNER JOIN 会丢 2 行；有明细的被放大
    conn.executemany("INSERT INTO orders VALUES (?,?,?)", [
        (1, 100.0, "paid"), (2, 200.0, "paid"), (3, 300.0, "paid"),
        (4, 400.0, "paid"), (5, 500.0, "paid"),
    ])
    conn.executemany("INSERT INTO order_items VALUES (?,?,?)", [
        (1, 1, 60.0), (2, 1, 40.0), (3, 2, 100.0),
        (4, 2, 100.0), (5, 3, 300.0),
    ])
    conn.commit()
    conn.close()
    src = SQLiteSource(path)
    return src, src.relations()


def codes(analysis):
    return {w.code for w in analysis.warnings}


def test_fanout_sum_on_parent_is_high(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    assert a.level == "high"
    assert "fanout_aggregate" in codes(a)
    warn = next(w for w in a.warnings if w.code == "fanout_aggregate")
    assert warn.suggestion and ("子" in warn.suggestion or "聚合" in warn.suggestion)


def test_sum_on_child_is_safe(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(i.amount) FROM order_items i JOIN orders o ON o.id = i.order_id",
        source, rels,
    )
    assert a.level == "none"
    assert "fanout_aggregate" not in codes(a)


def test_no_join_is_safe(src):
    source, rels = src
    a = analyze_sql("SELECT SUM(amount) FROM orders WHERE status = 'paid'", source, rels)
    assert a.level == "none"
    assert a.warnings == []


def test_count_distinct_on_parent_is_safe(src):
    source, rels = src
    a = analyze_sql(
        "SELECT COUNT(DISTINCT o.id) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    assert "fanout_aggregate" not in codes(a)


def test_count_without_distinct_is_flagged(src):
    source, rels = src
    a = analyze_sql(
        "SELECT COUNT(o.id) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    warn = next(w for w in a.warnings if w.code == "fanout_aggregate")
    # 计数场景的建议必须是 COUNT(DISTINCT ...)，不能写成 SUM
    assert "COUNT(DISTINCT" in warn.suggestion.upper().replace("DISTINCT ", "DISTINCT ")


def test_inner_join_loss_detected(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(i.amount) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    assert "inner_join_loss" in codes(a)
    loss = next(w for w in a.warnings if w.code == "inner_join_loss")
    assert "2" in loss.message  # 5 张订单里 2 张没有明细
    assert "LEFT JOIN" in (loss.suggestion or "").upper()


def test_left_join_avoids_loss_warning(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(i.amount) FROM orders o LEFT JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    assert "inner_join_loss" not in codes(a)


def test_ambiguous_same_name_column(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(amount) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    assert "ambiguous_column" in codes(a)


def test_summary_and_to_dict(src):
    source, rels = src
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM orders o JOIN order_items i ON o.id = i.order_id",
        source, rels,
    )
    summary = a.summary()
    assert "口径风险" in summary and "建议" in summary
    payload = a.to_dict()
    assert payload["risky"] is True and payload["level"] == "high"
    assert isinstance(payload["warnings"], list) and payload["warnings"]
    assert {"level", "code", "message", "suggestion"} <= set(payload["warnings"][0])


def test_empty_sql_is_noop(src):
    source, rels = src
    a = analyze_sql("", source, rels)
    assert a.level == "none" and a.warnings == []


# ---------------------------------------------------------------- 空外键丢行
@pytest.fixture()
def nulls(tmp_path):
    """散客订单：orders.customer_id 有 2 行为 NULL；staff_id 是 NOT NULL。"""
    path = tmp_path / "nulls.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE staff (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY, customer_id INTEGER, staff_id INTEGER NOT NULL,
            amount REAL, status TEXT
        );
        """
    )
    conn.executemany("INSERT INTO customers VALUES (?,?)", [(1, "甲"), (2, "乙"), (3, "丙")])
    conn.executemany("INSERT INTO staff VALUES (?,?)", [(9, "店员")])
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", [
        (1, 1, 9, 100.0, "paid"), (2, 1, 9, 200.0, "paid"),
        (3, 2, 9, 300.0, "paid"), (4, None, 9, 400.0, "paid"),
        (5, None, 9, 500.0, "paid"),
    ])
    conn.commit()
    conn.close()
    source = SQLiteSource(path)
    return source, source.relations()


def test_null_foreign_key_loss_detected(nulls):
    source, rels = nulls
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id",
        source, rels,
    )
    assert "null_foreign_key_loss" in codes(a)
    warn = next(w for w in a.warnings if w.code == "null_foreign_key_loss")
    assert "2" in warn.message           # 5 单里 2 单是散客
    assert "customer_id" in warn.message
    assert "LEFT JOIN" in (warn.suggestion or "").upper()
    assert a.level == "medium"           # 不升级成 high：业务上可能正该排除


def test_null_fk_loss_when_parent_written_first(nulls):
    """JOIN 的书写顺序不影响结论：customers 在前也是 INNER，一样丢。"""
    source, rels = nulls
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM customers c JOIN orders o ON c.id = o.customer_id",
        source, rels,
    )
    assert "null_foreign_key_loss" in codes(a)


def test_null_fk_safe_when_child_is_left_side(nulls):
    """orders 在最左侧用 LEFT JOIN 带 customers，散客单会被保留，不该报。"""
    source, rels = nulls
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM orders o LEFT JOIN customers c ON c.id = o.customer_id",
        source, rels,
    )
    assert "null_foreign_key_loss" not in codes(a)


def test_not_null_fk_not_flagged(nulls):
    """staff_id 是 NOT NULL，元数据就能排除，不必去数。"""
    source, rels = nulls
    a = analyze_sql(
        "SELECT SUM(o.amount) FROM orders o JOIN staff s ON s.id = o.staff_id",
        source, rels,
    )
    assert "null_foreign_key_loss" not in codes(a)


def test_null_fk_probe_is_cached(nulls, monkeypatch):
    """同一列连查两次只该探测一次，否则每次问答都多一次全表扫。"""
    source, rels = nulls
    calls = {"n": 0}
    origin = source.execute

    def counting(sql, *a, **kw):
        if "IS NULL" in sql:
            calls["n"] += 1
        return origin(sql, *a, **kw)

    monkeypatch.setattr(source, "execute", counting)
    sql = "SELECT SUM(o.amount) FROM orders o JOIN customers c ON c.id = o.customer_id"
    analyze_sql(sql, source, rels)
    analyze_sql(sql, source, rels)
    assert calls["n"] == 1
