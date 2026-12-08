# -*- coding: utf-8 -*-
"""数据字典：把「有哪些表、字段是什么、口径怎么定义」结构化暴露给前端。

上游只有一份 README 描述，界面无法展示元数据。本模块从 SQLite 系统表与
业务口径文档实时构建 catalog，供 Schema 浏览页、检索命中说明、字段提示使用。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .db import readonly_connection

# 表级业务说明：让前端不只是显示英文字段名，还能讲清业务含义
_TABLE_COMMENTS: dict[str, str] = {
    "stores": "门店维度表，记录门店所在城市，用于区域分布分析。",
    "customers": "客户维度表，含客户分层（企业/个人）与所在城市。",
    "products": "商品维度表，含品类、售价与成本，可计算毛利。",
    "orders": "订单事实表，每行一笔订单；amount 为订单金额，status 标记生命周期。",
    "order_items": "订单明细事实表，每行一个商品行项，qty 为件数，amount 为行金额。",
}

# 字段级说明：LLM 生成 SQL 时最容易搞错的口径都写在这里
_FIELD_COMMENTS: dict[tuple[str, str], str] = {
    ("orders", "amount"): "订单金额（元）。统计 GMV 时须过滤 status='已完成'。",
    ("orders", "status"): "订单状态：已完成 / 待发货 / 已取消。仅「已完成」计入销售额。",
    ("orders", "order_date"): "下单日期 YYYY-MM-DD，可用 substr(order_date,1,7) 按月聚合。",
    ("orders", "customer_id"): "关联 customers.id。",
    ("orders", "store_id"): "关联 stores.id。",
    ("order_items", "qty"): "商品件数，销量 SUM(qty)。",
    ("order_items", "amount"): "行项金额，品类销售额按此字段汇总。",
    ("order_items", "product_id"): "关联 products.id。",
    ("products", "price"): "商品售价（元）。",
    ("products", "cost"): "商品成本（元），price-cost 为单件毛利。",
    ("products", "category"): "商品品类：数码 / 家居 / 服饰。",
    ("customers", "segment"): "客户分层：企业 / 个人。",
    ("stores", "city"): "门店所在城市。",
}

_KEY_SQL = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DataCatalog:
    """只读元数据浏览器。

    两种取数路径：有 source（含 MySQL 直连）时从数据源读，注释优先用数据库
    自带的表/字段注释；否则保持原来的 SQLite 系统表路径。
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        notes_path: str | Path | None = None,
        schema_items: list[dict] | None = None,
        source=None,
    ) -> None:
        self.db_path = Path(db_path) if db_path else None
        self.notes_path = Path(notes_path) if notes_path else None
        self._schema_items = schema_items or []
        self.source = source

    def _table_names(self, conn) -> list[str]:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        return [r[0] for r in rows if _KEY_SQL.match(r[0])]

    def _tables_from_source(self) -> list[dict]:
        src = self.source
        out: list[dict] = []
        is_sqlite = getattr(src, "kind", "") == "sqlite"
        for name in src.tables():
            cols = src.columns(name)
            fields = [
                {
                    "name": c.name,
                    "type": c.type or "TEXT",
                    "notnull": not c.nullable,
                    "primary_key": c.pk,
                    # 内置零售库的字段口径写在本模块字典里；远程库用真实注释，
                    # 不能让零售口径误套到别的库上
                    "comment": (c.comment if c.comment else
                                (_FIELD_COMMENTS.get((name, c.name), "") if is_sqlite else "")),
                }
                for c in cols
            ]
            try:
                row_count = src.row_count(name) or 0
            except Exception:
                row_count = 0
            try:
                _, sample = src.execute(
                    f"SELECT * FROM {src.quote(name)} LIMIT 3", limit=3
                )
            except Exception:
                sample = []
            out.append(
                {
                    "table": name,
                    "comment": src.table_comment(name) or (
                        _TABLE_COMMENTS.get(name, "") if is_sqlite else ""
                    ),
                    "row_count": row_count,
                    "fields": fields,
                    "sample": sample,
                }
            )
        return out

    def tables(self) -> list[dict]:
        """返回每张表的字段、行数与样例值。"""
        if self.source is not None:
            return self._tables_from_source()

        conn = readonly_connection(self.db_path)
        out: list[dict] = []
        try:
            for name in self._table_names(conn):
                cols = conn.execute(f"PRAGMA table_info({name})").fetchall()
                fields = [
                    {
                        "name": c[1],
                        "type": c[2] or "TEXT",
                        "notnull": bool(c[3]),
                        "primary_key": bool(c[5]),
                        "comment": _FIELD_COMMENTS.get((name, c[1]), ""),
                    }
                    for c in cols
                ]
                row_count = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                sample_rows = conn.execute(f"SELECT * FROM {name} LIMIT 3").fetchall()
                sample = [
                    {f["name"]: value for f, value in zip(fields, row)}
                    for row in sample_rows
                ]
                out.append(
                    {
                        "table": name,
                        "comment": _TABLE_COMMENTS.get(name, ""),
                        "row_count": row_count,
                        "fields": fields,
                        "sample": sample,
                    }
                )
        finally:
            conn.close()
        return out

    def documents(self) -> list[dict]:
        """Schema RAG 实际索引了哪些文档（供前端解释「检索到了什么」）。"""
        return [
            {
                "index": i,
                "kind": item.get("kind", ""),
                "tables": item.get("tables", []),
                "text": item.get("text", ""),
            }
            for i, item in enumerate(self._schema_items, 1)
        ]

    def notes(self) -> list[str]:
        """业务口径原文，按空行切块。"""
        if not self.notes_path or not self.notes_path.exists():
            return []
        raw = self.notes_path.read_text(encoding="utf-8").strip()
        return [b.strip() for b in re.split(r"\n\s*\n", raw) if b.strip()]

    def overview(self) -> dict:
        tables = self.tables()
        return {
            "table_count": len(tables),
            "field_count": sum(len(t["fields"]) for t in tables),
            "row_count": sum(t["row_count"] for t in tables),
            "indexed_documents": len(self._schema_items),
            "business_notes": len(self.notes()),
            "tables": [{"table": t["table"], "row_count": t["row_count"]} for t in tables],
        }

    def search(self, keyword: str) -> list[dict]:
        """按字段名 / 表名 / 注释模糊检索，前端 Schema 页的搜索框用。"""
        kw = (keyword or "").strip().lower()
        if not kw:
            return self.tables()
        matched = []
        for table in self.tables():
            hit_fields = [
                f for f in table["fields"]
                if kw in f["name"].lower() or kw in f["comment"].lower()
            ]
            if kw in table["table"].lower() or kw in table["comment"].lower() or hit_fields:
                matched.append({**table, "matched_fields": [f["name"] for f in hit_fields]})
        return matched

    def as_dict(self) -> dict[str, Any]:
        return {
            "overview": self.overview(),
            "tables": self.tables(),
            "documents": self.documents(),
            "notes": self.notes(),
        }
