# -*- coding: utf-8 -*-
"""安全审计：把「谁在什么时候试图执行什么 SQL、为什么被拦」独立留痕。

查询历史是业务视角（问了什么、返回几行），审计是安全视角（危险语句、
拦截原因、来源）。两张表分开，前端「安全审计」页才有东西可看。
"""
from __future__ import annotations

import sqlite3
import time
from collections import Counter
from pathlib import Path

_SEVERITY = {
    "ddl": "high", "dml": "high", "multi_statement": "high",
    "forbidden_keyword": "high", "unauthorized_table": "medium",
    "syntax": "low", "not_select": "high", "comment": "medium",
}


class AuditLog:
    def __init__(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(p, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS audit_events (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id   TEXT,
                question   TEXT NOT NULL,
                sql        TEXT,
                status     TEXT NOT NULL,
                reason     TEXT,
                severity   TEXT,
                source     TEXT DEFAULT 'api',
                created_at REAL NOT NULL
            );
            """
        )
        # 老版本没有 dataset 列：补一列，历史行留空（补不回当时的库，只能靠数据验证兜底）
        try:
            self.conn.execute("ALTER TABLE audit_events ADD COLUMN dataset TEXT")
        except sqlite3.OperationalError:
            pass
        self.conn.commit()

    @staticmethod
    def classify(reason: str) -> str:
        low = (reason or "").lower()
        for key, level in _SEVERITY.items():
            if key in low:
                return level
        return "low" if not reason else "medium"

    def record(
        self,
        question: str,
        sql: str,
        status: str,
        reason: str = "",
        trace_id: str = "",
        source: str = "api",
        dataset: str = "",
    ) -> int:
        cur = self.conn.execute(
            "INSERT INTO audit_events (trace_id, question, sql, status, reason, severity, source, dataset, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (trace_id, question, sql, status, reason, self.classify(reason), source,
             dataset or "", time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def recent(self, limit: int = 50, status: str | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        if status:
            rows = self.conn.execute(
                "SELECT * FROM audit_events WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        rows = self.conn.execute("SELECT * FROM audit_events").fetchall()
        total = len(rows)
        blocked = sum(1 for r in rows if r["status"] == "blocked")
        reasons = Counter(r["reason"] or "（未注明）" for r in rows if r["status"] == "blocked")
        severity = Counter(r["severity"] or "low" for r in rows)
        days: Counter[str] = Counter()
        for r in rows:
            days[time.strftime("%Y-%m-%d", time.localtime(r["created_at"]))] += 1
        return {
            "total": total,
            "blocked": blocked,
            "allowed": total - blocked,
            "block_rate": round(blocked / total, 4) if total else 0.0,
            "by_reason": [{"reason": k, "count": v} for k, v in reasons.most_common()],
            "by_severity": dict(severity),
            "by_day": [{"day": d, "count": c} for d, c in sorted(days.items())],
        }

    def clear(self) -> None:
        self.conn.execute("DELETE FROM audit_events")
        self.conn.commit()


def reason_label(reason: str) -> str:
    """把内部校验原因翻译成中文，前端直接展示。"""
    mapping = {
        "not_select": "非 SELECT 语句",
        "ddl": "包含 DDL 语句",
        "dml": "包含写操作（INSERT/UPDATE/DELETE）",
        "multi_statement": "检测到多语句拼接",
        "forbidden_keyword": "命中危险关键字黑名单",
        "unauthorized_table": "引用了不在白名单内的表",
        "comment": "包含注释绕过尝试",
        "syntax": "SQL 语法预检未通过",
    }
    low = (reason or "").lower()
    for key, label in mapping.items():
        if key in low:
            return label
    return reason or "校验未通过"
