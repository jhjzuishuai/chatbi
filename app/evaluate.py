# -*- coding: utf-8 -*-
"""离线评测：把「感觉检索准」变成数字。

两类评测：
1. schema 检索：10 条标注问题 -> 期望命中的表，算 Recall@k / MRR
2. 端到端：8 条问题 -> 离线生成 SQL -> 安全校验 -> 执行 -> 与期望结果比对
调 EMBEDDING_DIM / SCHEMA_TOP_K 后重跑一次，就能量化说明优化效果。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .graph import BIRuntime
from .schema_store import SchemaStore


@dataclass(frozen=True)
class SchemaCase:
    query: str
    expected_table: str


SCHEMA_CASES: tuple[SchemaCase, ...] = (
    SchemaCase("一共有多少订单", "orders"),
    SchemaCase("已完成订单的总销售额", "orders"),
    SchemaCase("按月统计销售额", "orders"),
    SchemaCase("客单价怎么算", "orders"),
    SchemaCase("订单明细里的商品数量", "order_items"),
    SchemaCase("每个品类的销售额", "products"),
    SchemaCase("销量最高的商品", "products"),
    SchemaCase("商品成本和售价", "products"),
    SchemaCase("各城市有多少客户", "customers"),
    SchemaCase("门店分布在哪些城市", "stores"),
)


def _first_doc_rank(docs: list[dict], table: str) -> int | None:
    """目标表出现在「第几条文档」里（1 起）。

    不能把所有文档的 tables 摊平后取 index：一条业务口径文档可能同时标注
    orders 和 stores，摊平后 alphabet 序会让 stores 变成「第 2 名」，
    哪怕命中的第一条文档就在讲门店表。召回评测的单位应该是文档，不是表名。
    """
    for i, doc in enumerate(docs):
        if table in doc["tables"]:
            return i + 1
    return None


def evaluate_schema(store: SchemaStore, k: int | None = None) -> dict:
    """召回评测。

    k 的含义跟着检索粒度走：table 级是「选几张表」，doc 级是「取几段文档」。
    不传 k 时用 store 自己的默认（table_k / top_k），避免拿文档级的 4 去压表级。
    """
    hits = 0
    reciprocal = 0.0
    details = []
    level = getattr(store, "level", "doc")
    for case in SCHEMA_CASES:
        docs = store.retrieve(case.query, k=k)
        rank = _first_doc_rank(docs, case.expected_table)
        hits += int(rank is not None)
        reciprocal += 1.0 / rank if rank else 0.0
        details.append(
            {"query": case.query, "expected": case.expected_table,
             "rank": rank,
             "top1": (docs[0]["tables"][0] if docs and docs[0]["tables"] else None)}
        )
    total = len(SCHEMA_CASES) or 1
    effective = k
    if effective is None:
        effective = (getattr(store, "table_k", 4) if level == "table"
                     else getattr(store, "top_k", 4))
    return {
        "cases": len(SCHEMA_CASES), "k": effective, "level": level,
        "recall_at_k": round(hits / total, 4),
        "mrr": round(reciprocal / total, 4),
        "details": details,
    }


@dataclass(frozen=True)
class SQLCase:
    question: str
    check: Callable[[list[dict]], bool]
    label: str


def _one_col(row: dict, expected) -> bool:
    return bool(row) and list(row.values())[0] == expected


SQL_CASES: tuple[SQLCase, ...] = (
    SQLCase("一共有多少订单？", lambda r: len(r) == 1 and _one_col(r[0], 12), "订单总数=12"),
    SQLCase("已完成订单的总销售额是多少？", lambda r: len(r) == 1 and _one_col(r[0], 5151.0), "GMV=5151"),
    SQLCase("已完成订单有多少笔？", lambda r: len(r) == 1 and _one_col(r[0], 9), "已完成=9"),
    SQLCase("客单价是多少？", lambda r: len(r) == 1 and _one_col(r[0], 572.33), "客单价=572.33"),
    SQLCase("按月统计销售额", lambda r: len(r) == 3, "按月=3 行"),
    SQLCase("每个品类的销售额", lambda r: len(r) >= 2, "品类>=2 行"),
    SQLCase("销量最高的商品", lambda r: len(r) >= 2, "热销榜>=2 行"),
    SQLCase("各城市有多少客户", lambda r: len(r) >= 3, "城市>=3 行"),
)


def evaluate_sql(runtime: BIRuntime) -> dict:
    passed = 0
    details = []
    for case in SQL_CASES:
        result = runtime.query(case.question)
        ok = result["status"] == "ok" and case.check(result["rows"])
        passed += int(ok)
        first = result["rows"][0] if result["rows"] else None
        details.append(
            {"question": case.question, "label": case.label,
             "status": result["status"], "passed": ok, "first_row": first}
        )
    return {
        "cases": len(SQL_CASES),
        "passed": passed,
        "accuracy": round(passed / (len(SQL_CASES) or 1), 4),
        "details": details,
    }
