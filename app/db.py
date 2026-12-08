# -*- coding: utf-8 -*-
"""零售销售样例库与查询历史（标准库 sqlite3，零额外依赖）。

样例库是只读分析用的，与采购业务 CRUD 无关；固定数据保证评测可复现。
历史库独立存放，避免污染只读分析库。
"""
from __future__ import annotations

import csv
import io
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_DDL = """
DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS products;
DROP TABLE IF EXISTS customers;
DROP TABLE IF EXISTS stores;

CREATE TABLE stores (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    city    TEXT NOT NULL
);
CREATE TABLE customers (
    id      INTEGER PRIMARY KEY,
    name    TEXT NOT NULL,
    city    TEXT NOT NULL,
    segment TEXT NOT NULL
);
CREATE TABLE products (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL,
    category TEXT NOT NULL,
    price    REAL NOT NULL,
    cost     REAL NOT NULL
);
CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    order_no    TEXT NOT NULL,
    customer_id INTEGER NOT NULL,
    store_id    INTEGER NOT NULL,
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL,
    amount      REAL NOT NULL
);
CREATE TABLE order_items (
    id         INTEGER PRIMARY KEY,
    order_id   INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    qty        INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    amount     REAL NOT NULL
);
"""

_STORES = [(1, "北京旗舰店", "北京"), (2, "上海体验店", "上海"), (3, "深圳快闪店", "深圳")]
_CUSTOMERS = [
    (1, "张伟", "北京", "企业"), (2, "李娜", "上海", "个人"), (3, "王强", "深圳", "企业"),
    (4, "刘洋", "杭州", "个人"), (5, "陈静", "成都", "企业"),
]
_PRODUCTS = [
    (1, "无线耳机", "数码", 399.0, 220.0), (2, "机械键盘", "数码", 599.0, 350.0),
    (3, "智能台灯", "家居", 199.0, 110.0), (4, "纯棉T恤", "服饰", 99.0, 45.0),
    (5, "蓝牙音箱", "数码", 299.0, 170.0), (6, "收纳柜", "家居", 459.0, 280.0),
]
_ORDERS = [
    (1, "SO-2026-001", 1, 1, "2026-01-05", "已完成", 1299.0),
    (2, "SO-2026-002", 2, 1, "2026-01-12", "已完成", 599.0),
    (3, "SO-2026-003", 3, 2, "2026-01-20", "已取消", 199.0),
    (4, "SO-2026-004", 4, 2, "2026-02-02", "已完成", 399.0),
    (5, "SO-2026-005", 5, 3, "2026-02-08", "已完成", 899.0),
    (6, "SO-2026-006", 1, 1, "2026-02-14", "已完成", 299.0),
    (7, "SO-2026-007", 2, 2, "2026-02-21", "待发货", 99.0),
    (8, "SO-2026-008", 3, 3, "2026-03-01", "已完成", 459.0),
    (9, "SO-2026-009", 4, 1, "2026-03-06", "已完成", 199.0),
    (10, "SO-2026-010", 5, 2, "2026-03-11", "已完成", 599.0),
    (11, "SO-2026-011", 1, 3, "2026-03-15", "已取消", 1299.0),
    (12, "SO-2026-012", 2, 1, "2026-03-20", "已完成", 399.0),
]
_ITEMS = [
    (1, 1, 1, 2, 399.0, 798.0), (2, 1, 2, 1, 501.0, 501.0),
    (3, 2, 2, 1, 599.0, 599.0),
    (4, 4, 1, 1, 399.0, 399.0),
    (5, 5, 2, 1, 599.0, 599.0), (6, 5, 5, 1, 300.0, 300.0),
    (7, 6, 5, 1, 299.0, 299.0),
    (8, 8, 6, 1, 459.0, 459.0),
    (9, 9, 3, 1, 199.0, 199.0),
    (10, 10, 2, 1, 599.0, 599.0),
    (11, 12, 1, 1, 399.0, 399.0),
]


def init_sample_db(path: str | Path) -> None:
    """重建零售样例库（幂等，数据固定）。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p)
    try:
        conn.executescript(_DDL)
        conn.executemany("INSERT INTO stores VALUES (?,?,?)", _STORES)
        conn.executemany("INSERT INTO customers VALUES (?,?,?,?)", _CUSTOMERS)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?,?)", _PRODUCTS)
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?)", _ORDERS)
        conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", _ITEMS)
        conn.commit()
    finally:
        conn.close()


def readonly_connection(path: str | Path) -> sqlite3.Connection:
    """以只读模式打开分析库，任何写操作在驱动层就会被拒绝。"""
    p = Path(path).resolve().as_posix()
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True, check_same_thread=False)


def allowed_tables(path: str | Path) -> set[str]:
    conn = readonly_connection(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        return {r[0].lower() for r in rows}
    finally:
        conn.close()


class HistoryStore:
    """查询历史与运行指标：用独立库，不污染只读分析库。"""

    def __init__(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(p, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS queries (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id   TEXT NOT NULL,
                question   TEXT NOT NULL,
                sql        TEXT,
                status     TEXT NOT NULL,
                row_count  INTEGER DEFAULT 0,
                reason     TEXT,
                created_at REAL NOT NULL
            );
            """
        )
        self.conn.commit()

    def add(self, question: str, sql: str, status: str, row_count: int, reason: str = "") -> str:
        trace_id = uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO queries (trace_id, question, sql, status, row_count, reason, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (trace_id, question, sql, status, row_count, reason, time.time()),
        )
        self.conn.commit()
        return trace_id

    def recent(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM queries ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get(self, trace_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM queries WHERE trace_id=?", (trace_id,)).fetchone()
        return dict(r) if r else None

    def metrics(self) -> dict:
        total = self.conn.execute("SELECT COUNT(*) n FROM queries").fetchone()["n"]
        ok = self.conn.execute(
            "SELECT COUNT(*) n FROM queries WHERE status='ok'"
        ).fetchone()["n"]
        blocked = self.conn.execute(
            "SELECT COUNT(*) n FROM queries WHERE status='blocked'"
        ).fetchone()["n"]
        return {
            "queries": total,
            "succeeded": ok,
            "blocked": blocked,
            "block_rate": round(blocked / total, 4) if total else 0.0,
        }

    @staticmethod
    def to_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return buf.getvalue()
