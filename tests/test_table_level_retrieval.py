# -*- coding: utf-8 -*-
"""表级检索测试：先选表，再展开结构 / 取值 / 关系 / 口径。

锁住四件事：
1. 一张表只占一个候选位，不会被「结构 + 取值」两篇文档吃掉两个名额；
2. 选中表的结构文档必带——这才是「表级」的意义；
3. 业务口径按「涉及表」声明带出，不靠字面碰运气；
4. 声明了表却对不上当前库的旧口径必须丢弃，绝不能挂到第一张表上。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import init_sample_db
from app.schema_store import SchemaStore, parse_declared_tables

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    db = tmp_path_factory.mktemp("table_level") / "retail.db"
    init_sample_db(db)
    return SchemaStore(db, NOTES, dim=256, level="table", table_k=15)


# ---------------------------------------------------------------- 声明解析
def test_parse_declared_tables():
    known = {"orders", "products"}
    assert parse_declared_tables("涉及表：orders、products。", known) == (
        ["orders", "products"], True
    )
    # 有声明但一张都对不上：交给调用方丢弃
    assert parse_declared_tables("涉及表：film、actor。", known) == ([], True)
    # 没声明：退回字面匹配
    assert parse_declared_tables("销售额按 orders 汇总。", known) == ([], False)


# ---------------------------------------------------------------- 选表与展开
def test_table_level_covers_structure_of_every_chosen_table(store):
    docs = store.retrieve("按月统计销售额")
    schema_tables = {d["tables"][0] for d in docs if d["kind"] == "schema"}
    # 5 张表的库、table_k=15 → 全选，每张表都要有一份结构说明
    assert schema_tables == set(store.tables)


def test_one_table_takes_one_slot(store):
    """同一张表不能既靠结构文档又靠取值文档占两个候选位。"""
    docs = store.retrieve("销售额怎么算")
    schema_tables = [d["tables"][0] for d in docs if d["kind"] == "schema"]
    assert len(schema_tables) == len(set(schema_tables))


def test_business_note_follows_declared_tables(store):
    """问销售额时，「销售额与 GMV 口径」这段必须被带出来。"""
    docs = store.retrieve("销售额怎么算")
    text = "\n".join(d["text"] for d in docs)
    assert "销售额与 GMV 口径" in text


def test_global_notes_always_included(store):
    docs = store.retrieve("随便问点什么")
    kinds = {d["kind"] for d in docs}
    assert "metrics" in kinds          # 同名金额字段提醒属于全局，固定注入


def test_result_is_not_truncated_to_four_docs(store):
    """表级下不再受旧的 top_k=4 约束：5 张表要展开成十几篇。"""
    docs = store.retrieve("上个月华东卖得最好的商品")
    assert len(docs) > 4


# ---------------------------------------------------------------- 预算与规模
def test_budget_trims_but_keeps_one_schema_doc(tmp_path):
    db = tmp_path / "retail.db"
    init_sample_db(db)
    tiny = SchemaStore(db, NOTES, dim=64, level="table",
                       table_k=15, context_chars=600)
    docs = tiny.retrieve("上个月华东卖得最好的商品")
    assert any(d["kind"] == "schema" for d in docs), "预算再紧也要留一份字段清单"
    assert sum(len(d["text"]) for d in docs) < 3000


def test_more_tables_than_budget_only_top_k(tmp_path):
    """表多于 table_k 时只选前 k 张，不是把整库塞进去。"""
    db = tmp_path / "many.db"
    conn = sqlite3.connect(db)
    for i in range(30):
        conn.execute(
            f"CREATE TABLE t_{i:03d}(id INTEGER PRIMARY KEY, name TEXT, amount REAL)"
        )
    conn.commit()
    conn.close()
    big = SchemaStore(db, None, dim=64, level="table", table_k=6)
    docs = big.retrieve("金额最高的记录")
    chosen = {d["tables"][0] for d in docs if d["kind"] == "schema"}
    assert 0 < len(chosen) <= 6


# ---------------------------------------------------------------- 过期口径
def test_stale_notes_dropped_not_misattached(tmp_path):
    """换库但口径没换：对不上的口径丢弃，不能挂到当前库的第一张表上。"""
    db = tmp_path / "other.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE tickets(id INTEGER PRIMARY KEY, title TEXT, status TEXT)")
    conn.execute("INSERT INTO tickets(title, status) VALUES('卡纸', '待处理')")
    conn.commit()
    conn.close()

    st = SchemaStore(db, NOTES, dim=64, level="table")
    assert st.stale_notes, "旧口径应被识别为过期"
    for item in st.items:
        if item["kind"] == "business":
            assert item["tables"] == [], "错配口径不能挂到任何表上"
    docs = st.retrieve("销售额怎么算")
    assert all("已完成订单" not in d["text"] for d in docs)


# ---------------------------------------------------------------- 旧路径
def test_doc_level_still_works(tmp_path):
    """doc 级是旧的默认路径，保留作对照与回退。"""
    db = tmp_path / "retail.db"
    init_sample_db(db)
    old = SchemaStore(db, NOTES, dim=64, top_k=4, level="doc")
    assert len(old.retrieve("销售额怎么算")) == 4
