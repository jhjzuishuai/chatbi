# -*- coding: utf-8 -*-
"""SQL 生成层测试。"""
from __future__ import annotations

from app.llm import OfflineSQLGenerator, clean_llm_sql


def test_generate_gmv_uses_sum_and_completed_filter():
    sql = OfflineSQLGenerator().generate("已完成订单的总销售额是多少？")
    assert "SUM(amount)" in sql and "status='已完成'" in sql


def test_generate_order_count():
    sql = OfflineSQLGenerator().generate("一共有多少订单？")
    assert "COUNT(*)" in sql and "FROM orders" in sql


def test_generate_completed_order_count():
    sql = OfflineSQLGenerator().generate("已完成订单有多少笔？")
    assert "COUNT(*)" in sql and "status='已完成'" in sql


def test_generate_monthly_grouping():
    sql = OfflineSQLGenerator().generate("按月统计销售额")
    assert "substr(order_date,1,7)" in sql and "GROUP BY" in sql


def test_generate_join_for_category():
    sql = OfflineSQLGenerator().generate("每个品类的销售额")
    assert "JOIN products" in sql and "GROUP BY" in sql


def test_unknown_question_falls_back_to_safe_select():
    sql = OfflineSQLGenerator().generate("今天天气怎么样")
    assert sql.upper().startswith("SELECT") and "LIMIT" in sql


def test_clean_llm_sql_removes_fence_and_prose():
    raw = "好的，SQL 如下：\n```sql\nSELECT 1 FROM orders;\n```\n希望有帮助"
    assert clean_llm_sql(raw) == "SELECT 1 FROM orders"


def test_offline_generator_exposes_name():
    assert OfflineSQLGenerator().name == "offline-rule-based"
