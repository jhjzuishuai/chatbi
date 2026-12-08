# -*- coding: utf-8 -*-
"""ReAct 结果回填测试：轨迹展示截断，但 /query 的结果行不能跟着丢。

踩过的坑：ReAct 的 tool_result 为了前端展示被截到 800 字，service 又拿这份截断
文本去 json.loads，解析必然失败，于是 /query 的 rows 永远是空——而 answer 里
模型却照着真实数据列了 5 行，表格空着、回答有数，自相矛盾。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.service import ChatBIService

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"

PAYLOAD = {
    "status": "ok",
    "sql": "SELECT id, item FROM price WHERE item LIKE '%档案盒%'",
    "columns": ["id", "item"],
    "rows": [{"id": i, "item": "档案盒"} for i in range(1, 6)],
}

# 真实 tool_result 一次会带十几二十行、每行多个中文字段，序列化后远超 800 字
LONG_PAYLOAD = {
    **PAYLOAD,
    "rows": [
        {"id": i, "item": "档案盒", "unit_price": 8.6, "quantity": 300,
         "purchased_at": "2026-06-05", "amount": 2580.0}
        for i in range(1, 31)
    ],
}


@pytest.fixture()
def service(tmp_path):
    db = tmp_path / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline", agent_mode="workflow", db_path=db,
        history_path=tmp_path / "h.db", schema_notes=NOTES,
        vector_path=tmp_path / "v.db", vector_backend="memory",
        datasets_dir=tmp_path / "datasets", audit_path=tmp_path / "a.db",
    )
    return ChatBIService(s)


def test_truncated_trajectory_alone_yields_no_rows(service):
    """截断到 800 字的 tool_result 解析不出 JSON —— 这是必须绕开的旧路径。"""
    full = json.dumps(LONG_PAYLOAD, ensure_ascii=False)
    assert len(full) > 800, "测试数据必须真的超过展示截断长度"
    truncated = full[:800]
    with pytest.raises(json.JSONDecodeError):
        json.loads(truncated)
    sql, columns, rows, _ = service._extract_from_trajectory([
        {"kind": "decision", "calls": [{"name": "run_readonly_sql",
                                        "args": {"sql": LONG_PAYLOAD["sql"]}}]},
        {"kind": "tool_result", "name": "run_readonly_sql", "content": truncated},
    ])
    assert sql == PAYLOAD["sql"]      # SQL 从 decision 里仍能取到
    assert rows == []                 # 行彻底拿不到 —— 所以必须另给完整 payload


def test_sql_result_fills_rows_despite_truncation(service):
    fake = {
        "status": "ok",
        "answer": "档案盒共有 5 条采购记录。",
        "trajectory": [
            {"kind": "decision", "calls": [{"name": "run_readonly_sql",
                                            "args": {"sql": PAYLOAD["sql"]}}]},
            {"kind": "tool_result", "name": "run_readonly_sql",
             "content": json.dumps(PAYLOAD, ensure_ascii=False)[:800]},
        ],
        "sql_result": PAYLOAD,
        "tools_used": ["run_readonly_sql"],
    }
    service.react.chat = lambda question, thread_id: fake
    out = service._query_via_react("档案盒的采购记录")
    assert out["status"] == "ok"
    assert out["sql"] == PAYLOAD["sql"]
    assert out["columns"] == PAYLOAD["columns"]
    assert len(out["rows"]) == 5
    assert out["tables"] == ["price"]
