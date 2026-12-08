# -*- coding: utf-8 -*-
"""可视化推荐：根据结果集的列类型，自动决定用表格 / 柱状图 / 折线图 / 饼图 / 指标卡。

前端不硬编码图表类型，而是消费本模块输出的 chart payload，
这样「为什么这张表画成折线」在后端有确定规则、可单测、面试讲得清。
"""
from __future__ import annotations

import re
from typing import Any

_TIME_HINT = re.compile(r"月|日|年|date|month|day|week|quarter|时间|period", re.IGNORECASE)
_COUNT_HINT = re.compile(r"count|数量|数|cnt|总数|笔数|件数", re.IGNORECASE)
_MONEY_HINT = re.compile(r"amount|金额|销售额|营收|gmv|price|价|收入|cost|成本", re.IGNORECASE)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_null(value: Any) -> bool:
    return value is None or value == ""


def infer_columns(columns: list[str], rows: list[dict]) -> dict[str, list[str]]:
    """把列分成 time / numeric / category / text 四类。"""
    result: dict[str, list[str]] = {"time": [], "numeric": [], "category": [], "text": []}
    for col in columns:
        values = [r.get(col) for r in rows if not _is_null(r.get(col))]
        if not values:
            result["text"].append(col)
            continue
        if all(_is_number(v) for v in values):
            result["numeric"].append(col)
            continue
        if _TIME_HINT.search(col):
            result["time"].append(col)
            continue
        # 纯字符串列：取值少且重复度高视为类别列
        distinct = {str(v) for v in values}
        if len(distinct) <= max(2, len(values) // 2) and all(isinstance(v, str) for v in values):
            result["category"].append(col)
        else:
            result["text"].append(col)
    return result


def _points(rows: list[dict], label_field: str | None, value_field: str) -> list[dict]:
    points = []
    for i, row in enumerate(rows):
        raw = row.get(value_field)
        if not _is_number(raw):
            continue
        label = str(row.get(label_field, "") if label_field else "") or f"#{i + 1}"
        points.append({"label": label, "value": float(raw)})
    return points


def _unit_of(field: str) -> str:
    if _MONEY_HINT.search(field):
        return "元"
    if _COUNT_HINT.search(field):
        return "个"
    return ""


def recommend(columns: list[str], rows: list[dict]) -> dict:
    """返回给前端的 chart payload。前端只按 type 分派渲染，不自己猜类型。"""
    if not columns or not rows:
        return {
            "type": "empty", "title": "暂无数据", "reason": "结果集为空",
            "points": [], "x_field": "", "y_field": "", "unit": "",
            "columns": columns, "rows": rows,
        }

    kinds = infer_columns(columns, rows)
    numeric = kinds["numeric"]
    # 单值结果用指标卡，最直观
    if len(rows) == 1 and len(numeric) == 1 and len(columns) <= 2:
        field = numeric[0]
        return {
            "type": "metric",
            "title": field,
            "reason": "结果只有一个数值，用指标卡突出显示",
            "points": [{"label": field, "value": float(rows[0][field])}],
            "x_field": "", "y_field": field, "unit": _unit_of(field),
            "columns": columns, "rows": rows,
        }

    # 时间列 + 数值列 -> 折线图（趋势）
    if kinds["time"] and numeric:
        x, y = kinds["time"][0], numeric[0]
        return {
            "type": "line", "title": f"{y} 随 {x} 的变化",
            "reason": "检测到时间维度，用折线图展示趋势",
            "points": _points(rows, x, y), "x_field": x, "y_field": y,
            "unit": _unit_of(y), "columns": columns, "rows": rows,
        }

    # 类别列 + 数值列 -> 柱状图；类别少时改用饼图看占比
    label = (kinds["category"] or kinds["text"] or [None])[0]
    if label and numeric:
        y = numeric[0]
        points = _points(rows, label, y)
        if not points:
            return {
                "type": "table", "title": "结果明细", "reason": "数值列无有效数据，退回表格",
                "points": [], "x_field": label, "y_field": y, "unit": _unit_of(y),
                "columns": columns, "rows": rows,
            }
        chart = "pie" if 2 <= len(points) <= 5 else "bar"
        return {
            "type": chart,
            "title": f"{y} 按 {label} 分布",
            "reason": (
                "类别数≤5，饼图更直观展示占比" if chart == "pie"
                else "类别+数值维度，柱状图便于横向比较"
            ),
            "points": points, "x_field": label, "y_field": y, "unit": _unit_of(y),
            "columns": columns, "rows": rows,
        }

    return {
        "type": "table", "title": "结果明细", "reason": "未识别到可聚合的数值维度，使用表格",
        "points": [], "x_field": "", "y_field": "", "unit": "",
        "columns": columns, "rows": rows,
    }


def normalize_number(value: float, unit: str = "") -> str:
    """前端轴标签用，避免长数字撑破布局。"""
    if abs(value) >= 10000:
        return f"{value / 10000:.1f}万{unit}"
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.2f}{unit}"
    return f"{int(value)}{unit}"


def table_view(columns: list[str], rows: list[dict], max_rows: int = 50) -> dict:
    """前端表格视图的分页/截断信息。"""
    return {
        "columns": columns,
        "rows": rows[:max_rows],
        "total": len(rows),
        "truncated": len(rows) > max_rows,
    }
