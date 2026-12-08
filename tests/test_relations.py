# -*- coding: utf-8 -*-
"""表关系四层来源：人工声明 / 建表语句 / 日志统计 / 元数据推断。

这组测试锁三件事：
1. 三个解析器（人工文件、DDL、历史 SQL）读得对，也不把噪音读进来；
2. 优先级真的生效：人工写过的字段对，自动推断不会再覆盖一次；
3. 每条关系都带得出「凭什么」（来源 + 支持次数 + 置信度）。
"""
from __future__ import annotations

import sqlite3

import pytest

from app.datasource import Relation, SQLiteSource
from app.relations import (
    load_hints,
    mine_sql,
    mine_sqls,
    parse_ddl,
    parse_manual,
)


@pytest.fixture()
def shop_db(tmp_path):
    path = tmp_path / "shop.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, amount REAL);
        CREATE TABLE order_items (
            id INTEGER PRIMARY KEY, order_id INTEGER, product_id INTEGER, amount REAL
        );
        CREATE TABLE products (id INTEGER PRIMARY KEY, name TEXT);
        """
    )
    conn.executemany("INSERT INTO customers VALUES (?,?)", [(1, "张三"), (2, "李四")])
    conn.executemany("INSERT INTO orders VALUES (?,?,?)", [
        (1, 1, 100.0), (2, 1, 200.0), (3, 2, 300.0),
    ])
    conn.executemany("INSERT INTO order_items VALUES (?,?,?,?)", [
        (1, 1, 1, 60.0), (2, 1, 2, 40.0), (3, 2, 1, 200.0), (4, 3, 2, 300.0),
    ])
    conn.executemany("INSERT INTO products VALUES (?,?)", [(1, "苹果"), (2, "梨")])
    conn.commit()
    conn.close()
    return path


# ---------------------------------------------------------------- 人工文件

def test_parse_manual_both_arrow_directions():
    text = """
# 片段属于文档
chunk.doc_id -> doc.id          一对多
orders.id <- order_items.order_id
orders.customer_id => customers.id
orders.store_id -> stores.id 多对一  # 门店
这行没有箭头，应该被忽略
chunk.doc_id -> doc.id          重复行只留一条
"""
    got = parse_manual(text)
    pairs = {(r["child"], r["child_col"], r["parent"], r["parent_col"]) for r in got}
    assert ("chunk", "doc_id", "doc", "id") in pairs
    assert ("order_items", "order_id", "orders", "id") in pairs  # 反向箭头被掰正
    assert ("orders", "customer_id", "customers", "id") in pairs
    assert ("orders", "store_id", "stores", "id") in pairs
    assert len(got) == 4


def test_parse_manual_ignores_garbage():
    assert parse_manual("") == []
    assert parse_manual(";;;") == []
    assert parse_manual("orders -> customers") == []          # 没有字段名
    assert parse_manual("orders.a -> customers") == []


# ---------------------------------------------------------------- 建表语句

def test_parse_ddl_table_and_inline_foreign_keys():
    ddl = """
    CREATE TABLE IF NOT EXISTS orders (
      id INT PRIMARY KEY,
      customer_id INT NOT NULL,
      amount DECIMAL(10,2),
      CONSTRAINT fk_c FOREIGN KEY (customer_id) REFERENCES customers(id)
    );
    create table order_items (
      id bigint primary key,
      order_id bigint references orders(id),
      note varchar(20)
    );
    """
    got = {(r["child"], r["child_col"], r["parent"], r["parent_col"]) for r in parse_ddl(ddl)}
    assert got == {
        ("orders", "customer_id", "customers", "id"),
        ("order_items", "order_id", "orders", "id"),
    }


def test_parse_ddl_survives_decimal_commas_and_self_reference():
    ddl = """
    CREATE TABLE prices (
      id INT PRIMARY KEY,
      amount DECIMAL(12, 2),
      tax DECIMAL(12, 2),
      FOREIGN KEY (id) REFERENCES prices(id)
    );
    """
    assert parse_ddl(ddl) == []      # 自关联先不收，避免把「父子同表」写成跨表关系


# ---------------------------------------------------------------- 日志统计

def test_mine_sql_reads_on_and_comma_join():
    assert mine_sql(
        "SELECT * FROM order_items oi JOIN products p ON p.id = oi.product_id"
    ) == [("products", "id", "order_items", "product_id")]
    # 老式逗号连接：FROM 后面两张表，条件写在 WHERE
    assert mine_sql(
        "SELECT * FROM order_items i, orders o WHERE i.order_id = o.id"
    ) == [("order_items", "order_id", "orders", "id")]


def test_mine_sql_multiple_joins_and_using():
    pairs = mine_sql(
        "SELECT * FROM orders o "
        "JOIN customers c ON c.id = o.customer_id "
        "JOIN order_items i ON i.order_id = o.id"
    )
    assert len(pairs) == 2
    assert mine_sql("SELECT * FROM chunk JOIN doc USING (doc_id)") == [
        ("chunk", "doc_id", "doc", "doc_id")
    ]


def test_mine_sql_ignores_subquery_alias_and_self_join():
    # 子查询别名没有真实表名，不能凭空造一条关系
    assert mine_sql(
        "SELECT * FROM (SELECT id FROM orders) x JOIN customers c ON c.id = x.id"
    ) == []
    assert mine_sql("SELECT * FROM orders a JOIN orders b ON a.id = b.parent_id") == []
    assert mine_sql("SELECT COUNT(*) FROM orders") == []


def test_mine_sqls_counts_support_once_per_sql():
    sqls = [
        "SELECT * FROM a JOIN b ON b.id = a.b_id",
        "SELECT * FROM a x JOIN b y ON y.id = x.b_id",
        "SELECT * FROM a JOIN b ON b.id = a.b_id",
        "SELECT 1",                                          # 没有 JOIN，跳过
    ]
    got = mine_sqls(sqls, min_support=1)
    assert len(got) == 1
    assert got[0]["support"] == 3

    # 同一条 SQL 里把同一个连接条件写两遍（AND 重复），只算一次，避免刷分
    repeated = "SELECT * FROM a JOIN b ON b.id = a.b_id AND b.id = a.b_id"
    assert mine_sqls([repeated], min_support=1)[0]["support"] == 1


def test_mine_sqls_threshold_filters_noise():
    one = ["SELECT * FROM a JOIN b ON b.id = a.b_id"]
    assert mine_sqls(one, min_support=2) == []
    assert mine_sqls(one * 3, min_support=2)[0]["support"] == 3


def test_read_audit_sqls_filters_dataset_and_status(tmp_path):
    """不同库的同名表不能互相借证据：只数当前数据集的、且跑成功过的 SQL。"""
    from app.audit import AuditLog
    from app.relations import read_audit_sqls

    path = tmp_path / "audit.db"
    log = AuditLog(path)
    sql = "SELECT * FROM orders o JOIN customers c ON c.id = o.customer_id"
    log.record("q", sql, "ok", dataset="ds_A")
    log.record("q", sql, "ok", dataset="ds_B")
    log.record("q", sql, "blocked", dataset="ds_A")     # 被拦住的不算证据
    assert len(read_audit_sqls(path, dataset="ds_A")) == 1
    assert len(read_audit_sqls(path, dataset="ds_B")) == 1
    assert len(read_audit_sqls(path)) == 2


def test_audit_log_migrates_old_schema(tmp_path):
    """老审计库没有 dataset 列：打开时自动补列，历史行留空但仍可统计。"""
    import sqlite3

    from app.audit import AuditLog

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE audit_events (id INTEGER PRIMARY KEY, trace_id TEXT,"
        " question TEXT, sql TEXT, status TEXT, reason TEXT, severity TEXT,"
        " source TEXT, created_at REAL)"
    )
    conn.execute(
        "INSERT INTO audit_events (question, sql, status, created_at) "
        "VALUES ('q', 'SELECT 1 FROM orders', 'ok', 0)"
    )
    conn.commit()
    conn.close()

    log = AuditLog(path)
    log.record("q", "SELECT 1 FROM orders", "ok", dataset="ds_new")
    cols = [r[1] for r in log.conn.execute("PRAGMA table_info(audit_events)")]
    assert "dataset" in cols
    rows = log.conn.execute("SELECT dataset FROM audit_events ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [None, "ds_new"]


def test_read_audit_sqls_filters_dataset_and_status(tmp_path):
    """不同库的同名表不能互相借证据：只数当前数据集的、且跑成功过的 SQL。"""
    from app.audit import AuditLog
    from app.relations import read_audit_sqls

    path = tmp_path / "audit.db"
    log = AuditLog(path)
    sql = "SELECT * FROM orders o JOIN customers c ON c.id = o.customer_id"
    log.record("q", sql, "ok", dataset="ds_A")
    log.record("q", sql, "ok", dataset="ds_B")
    log.record("q", sql, "blocked", dataset="ds_A")     # 被拦住的不算证据
    assert len(read_audit_sqls(path, dataset="ds_A")) == 1
    assert len(read_audit_sqls(path, dataset="ds_B")) == 1
    assert len(read_audit_sqls(path)) == 2


def test_audit_log_migrates_old_schema(tmp_path):
    """老审计库没有 dataset 列：打开时自动补列，历史行留空但仍可统计。"""
    import sqlite3

    from app.audit import AuditLog

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE audit_events (id INTEGER PRIMARY KEY, trace_id TEXT,"
        " question TEXT, sql TEXT, status TEXT, reason TEXT, severity TEXT,"
        " source TEXT, created_at REAL)"
    )
    conn.execute(
        "INSERT INTO audit_events (question, sql, status, created_at) "
        "VALUES ('q', 'SELECT 1 FROM orders', 'ok', 0)"
    )
    conn.commit()
    conn.close()

    log = AuditLog(path)
    log.record("q", "SELECT 1 FROM orders", "ok", dataset="ds_new")
    cols = [r[1] for r in log.conn.execute("PRAGMA table_info(audit_events)")]
    assert "dataset" in cols
    rows = log.conn.execute("SELECT dataset FROM audit_events ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [None, "ds_new"]


# ---------------------------------------------------------------- 合并与优先级

def test_manual_wins_over_inferred_and_keeps_evidence(shop_db):
    src = SQLiteSource(shop_db)
    hints = load_hints(None, log_sqls=[])
    hints.manual = [{"child": "orders", "child_col": "customer_id",
                     "parent": "customers", "parent_col": "id"}]
    rels = src.relations(hints)
    hit = [r for r in rels if r.child == "orders" and r.child_col == "customer_id"]
    assert len(hit) == 1                       # 人工写过的字段对不会被推断再来一条
    assert hit[0].origin == "manual"
    assert hit[0].confidence == "confirmed"
    assert "人工声明" in hit[0].evidence


def test_log_support_upgrades_existing_relation(shop_db):
    src = SQLiteSource(shop_db)
    hints = load_hints(None, log_sqls=[
        "SELECT * FROM order_items oi JOIN products p ON p.id = oi.product_id",
    ] * 4)
    rels = src.relations(hints)
    hit = [r for r in rels if r.child == "order_items" and r.child_col == "product_id"]
    assert len(hit) == 1
    assert hit[0].origin == "log"
    assert hit[0].support == 4
    assert hit[0].confidence == "high"
    assert hit[0].one_to_many is True          # 方向由「那一列唯不唯一」判定


def test_ddl_direction_conflict_is_reported(shop_db, tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("## 口径\n", encoding="utf-8")
    (tmp_path / "relations.md").write_text(
        "orders.id -> order_items.order_id 多对一\n", encoding="utf-8")
    (tmp_path / "schema.sql").write_text(
        "CREATE TABLE order_items (id INT PRIMARY KEY, order_id INT, "
        "FOREIGN KEY (order_id) REFERENCES orders(id));", encoding="utf-8")
    hints = load_hints(notes)
    rels = SQLiteSource(shop_db).relations(hints)
    assert rels[0].origin == "manual"
    assert rels[0].one_to_many is False        # 子表那一列是主键 → 不可能是「一对多」
    src = SQLiteSource(shop_db)
    src.relations(hints)
    assert any("方向冲突" in note for note in src.skipped_relations)


def test_unknown_table_in_manual_is_skipped_with_note(shop_db):
    src = SQLiteSource(shop_db)
    hints = load_hints(None, log_sqls=[])
    hints.manual = [{"child": "ghost", "child_col": "doc_id",
                     "parent": "doc", "parent_col": "id"}]
    rels = src.relations(hints)
    assert all(r.child != "ghost" for r in rels)
    assert any("ghost.doc_id" in note for note in src.skipped_relations)


def test_log_relation_is_added_with_support(shop_db):
    """日志里出现、但命名推断猜不到的字段对（products.id <- order_items.product_id 能猜到，
    这里换成猜不到的组合）也要能进索引，并带出支持次数。"""
    src = SQLiteSource(shop_db)
    hints = load_hints(None, log_sqls=[])
    hints.log = [{"a": "products", "a_col": "id", "b": "order_items",
                  "b_col": "product_id", "support": 9}]
    rel = [r for r in src.relations(hints)
           if r.child == "order_items" and r.child_col == "product_id"][0]
    assert rel.origin == "log" and rel.support == 9


def test_store_picks_up_manual_file_and_writes_evidence(shop_db, tmp_path):
    """端到端：目录里有 relations.md 就自动生效，关系文档里能看到出处。"""
    from dataclasses import replace

    from app.config import settings
    from app.schema_store import build_schema_store

    notes = tmp_path / "notes.md"
    notes.write_text("## 口径\n\n涉及表：orders\n", encoding="utf-8")
    (tmp_path / "relations.md").write_text(
        "orders.customer_id -> customers.id 一对多\n", encoding="utf-8")
    s = replace(settings, vector_backend="memory", embedding_backend="hash",
                relation_log_mining=False)
    store = build_schema_store(s, shop_db, notes, namespace="rel_e2e")
    rel = [r for r in store.relations if r.child == "orders"
           and r.child_col == "customer_id"][0]
    assert rel.origin == "manual"
    doc = store.source.relation_document(store.relations)
    assert "人工声明" in doc
    summary = store.relation_summary()
    assert summary["manual"] == 1 and summary["confirmed"] >= 1


# ---------------------------------------------------------------- 置信度

def test_confidence_tiers():
    assert Relation("a", "b", origin="foreign_key").confidence == "confirmed"
    assert Relation("a", "b", origin="log", support=9).confidence == "confirmed"
    assert Relation("a", "b", origin="log", support=1).confidence == "high"
    clean = Relation("a", "b", child_total=10, orphans=0, origin="inferred")
    assert clean.confidence == "high"
    dirty = Relation("a", "b", child_total=10, orphans=3, origin="inferred")
    assert dirty.confidence == "medium"
    # 人工声明不因脏数据降级：数据脏不等于关系定义错
    manual = Relation("a", "b", child_total=10, orphans=9, origin="manual")
    assert manual.reliable is True
    assert manual.confidence == "confirmed"
