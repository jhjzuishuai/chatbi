# -*- coding: utf-8 -*-
"""可视化推荐测试：列类型推断与图表类型决策。"""
from __future__ import annotations

from app.viz import infer_columns, normalize_number, recommend, table_view


def test_infer_columns_splits_types():
    kinds = infer_columns(
        ["月份", "销售额", "品类", "备注"],
        [{"月份": "2025-01", "销售额": 100.0, "品类": "数码", "备注": "长文本说明一"},
         {"月份": "2025-02", "销售额": 200.0, "品类": "家居", "备注": "长文本说明二"}],
    )
    assert "销售额" in kinds["numeric"]
    assert "月份" in kinds["time"]
    assert "品类" in kinds["category"]


def test_recommend_metric_for_single_value():
    chart = recommend(["订单数"], [{"订单数": 12}])
    assert chart["type"] == "metric"
    assert chart["points"] == [{"label": "订单数", "value": 12.0}]
    assert chart["unit"] == "个"


def test_recommend_line_for_time_series():
    chart = recommend(
        ["月份", "销售额"],
        [{"月份": "2025-01", "销售额": 100}, {"月份": "2025-02", "销售额": 200}],
    )
    assert chart["type"] == "line"
    assert chart["x_field"] == "月份" and chart["y_field"] == "销售额"
    assert len(chart["points"]) == 2


def test_recommend_pie_for_few_categories():
    chart = recommend(
        ["品类", "销售额"],
        [{"品类": "数码", "销售额": 4493}, {"品类": "家居", "销售额": 658}],
    )
    assert chart["type"] == "pie"
    assert chart["unit"] == "元"


def test_recommend_bar_for_many_categories():
    rows = [{"门店": f"店{i}", "订单数": i * 10} for i in range(8)]
    chart = recommend(["门店", "订单数"], rows)
    assert chart["type"] == "bar" and len(chart["points"]) == 8


def test_recommend_empty_and_table_fallback():
    empty = recommend([], [])
    assert empty["type"] == "empty" and empty["points"] == []
    chart = recommend(["备注"], [{"备注": "纯文本一"}, {"备注": "纯文本二"}])
    assert chart["type"] == "table"


def test_recommend_blocked_result_is_safe():
    # 被拦截的查询 columns/rows 为空，不应抛异常
    chart = recommend([], [])
    assert chart["type"] == "empty"


def test_normalize_number():
    assert normalize_number(12345) == "1.2万"
    assert normalize_number(12345, "元") == "1.2万元"
    assert normalize_number(3.14159) == "3.14"
    assert normalize_number(12.0) == "12"


def test_table_view_truncates():
    rows = [{"n": i} for i in range(80)]
    view = table_view(["n"], rows, max_rows=50)
    assert view["total"] == 80 and len(view["rows"]) == 50
    assert view["truncated"] is True
