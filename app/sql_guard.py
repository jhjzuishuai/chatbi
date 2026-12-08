# -*- coding: utf-8 -*-
"""SQL 安全闸门：大模型生成的 SQL 一律不可信，必须先过这一层。

上游的 bug：validate_sql 返回 False 只打日志，接着照样 execute_sql。
本模块把「校验」做成 LangGraph 的条件边，不通过就直接走 reject 分支，
根本不会进入执行节点。
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from . import observability
from .db import readonly_connection

# 任何写操作 / 结构变更 / 附加数据库 / 危险函数一律拒绝
DISALLOWED_KEYWORDS = (
    "insert", "update", "delete", "drop", "alter", "create", "replace",
    "truncate", "attach", "detach", "pragma", "vacuum", "merge", "reindex",
    "load_extension", "readfile", "writefile",
)
_TABLE_RE = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)
_LIMIT_RE = re.compile(r"\blimit\s+\d+", re.IGNORECASE)


def clean_sql(raw: str) -> str:
    """清理 LLM 常见的 markdown 代码围栏与尾部分号。"""
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:sql)?\s*", "", s, flags=re.IGNORECASE)
    s = s.replace("```", "").strip()
    s = s.rstrip(";").strip()
    m = re.search(r"(select\b.*|with\b.*)", s, flags=re.IGNORECASE | re.DOTALL)
    return (m.group(1).strip() if m else s)


def extract_tables(sql: str) -> set[str]:
    return {t.lower() for t in _TABLE_RE.findall(sql)}


def enforce_limit(sql: str, row_limit: int) -> str:
    if _LIMIT_RE.search(sql):
        return sql
    return f"{sql} LIMIT {row_limit}"


def validate_sql(sql: str, allowed_tables: set[str], row_limit: int = 200) -> tuple[bool, str, str]:
    """返回 (是否通过, 原因, 规范化后的 SQL)。"""
    s = clean_sql(sql)
    if not s:
        return False, "生成结果为空或不是 SQL", ""
    if ";" in s:
        return False, "不允许多条语句（检测到分号）", ""
    if "--" in s or "/*" in s or "*/" in s:
        return False, "不允许 SQL 注释", ""
    if not re.match(r"^\s*(select|with)\b", s, re.IGNORECASE):
        return False, "只允许 SELECT 查询", ""
    for kw in DISALLOWED_KEYWORDS:
        if re.search(rf"\b{kw}\b", s, re.IGNORECASE):
            return False, f"检测到禁用关键字：{kw}", ""
    tables = extract_tables(s)
    if not tables:
        return False, "未识别到查询表", ""
    illegal = tables - allowed_tables
    if illegal:
        return False, f"引用了未授权的表：{', '.join(sorted(illegal))}", ""
    return True, "ok", enforce_limit(s, row_limit)


def intent_check(question: str, sql: str) -> tuple[bool, str]:
    """意图-语句一致性：问「前 N / 排名 / 最高」却没排序，数字可能对但答非所问。

    只做能确定性判断的两件事：要不要 ORDER BY、有没有 LIMIT N。
    不判断指标选得对不对（那属于语义层，交给口径文档与人工复核）。
    这类问题属于生成质量，可进自纠回环重写，不算安全违规。
    """
    q = str(question or "")
    s = str(sql or "")
    if not re.search(r"(前\s*\d+|top\s*\d+|排名|最高|最低|最多|最少|最好|最差|最大|最小)",
                     q, re.IGNORECASE):
        return True, "ok"
    if "order by" not in s.lower():
        return False, "问题要求排名或前 N 条，但 SQL 缺少 ORDER BY（生成质量问题，可重写）"
    m = re.search(r"(?:前|top)\s*(\d+)|(\d+)\s*(?:个|家|名|款|条|项|种|位|座)",
                  q, re.IGNORECASE)
    n = int(m.group(1) or m.group(2)) if m else None
    if n and not re.search(rf"\blimit\s+{n}\b", s, re.IGNORECASE):
        return False, f"问题要求前 {n} 条，但 SQL 没有 LIMIT {n}（不能用默认行数上限代替）"
    return True, "ok"


def recoverable(reason: str) -> bool:
    """只有「可恢复的生成质量错误」才允许 Agent 自纠重写 SQL。

    安全类错误（DDL/DML/多语句/注释/危险关键字/未授权表）一律直接 reject：
    不能给模型第二次机会去「重写」一条攻击语句，否则护栏会被重试绕过。
    可恢复的只有：语法错误（模型写错函数/拼写）与空输出。
    """
    low = (reason or "").lower()
    if any(k in low for k in (
        "ddl", "dml", "禁用关键字", "forbidden", "insert", "update", "delete",
        "drop", "多语句", "注释", "只允许 select", "未授权", "unauthorized",
        "非法", "空或不是 sql",
    )):
        return False
    # 排序 / 行数这类「答非所问」属于生成质量，允许模型带着原因重写
    if any(k in low for k in ("order by", "排序", "limit", "前 n", "前n")):
        return True
    return "语法" in (reason or "") or "syntax" in low


def syntax_check(sql: str, db_path: str | Path | None = None,
                 source=None) -> tuple[bool, str]:
    """执行前的语法预检：只生成执行计划，不执行查询、不读数据。

    传入 source 时由数据源自己决定方言（SQLite 用 EXPLAIN QUERY PLAN，
    MySQL 用 EXPLAIN）；只给 db_path 时保持原来的本地库行为。
    """
    if source is not None:
        return source.syntax_check(sql)
    try:
        conn = readonly_connection(db_path)
        try:
            conn.execute("EXPLAIN QUERY PLAN " + sql)
        finally:
            conn.close()
        return True, "ok"
    except sqlite3.Error as exc:
        return False, f"SQL 语法错误：{exc}"


def execute_readonly(
    sql: str,
    db_path: str | Path | None = None,
    row_limit: int = 200,
    timeout: float = 3.0,
    source=None,
) -> tuple[list[str], list[dict[str, Any]]]:
    """只读执行 + 行数上限，返回列名与字典行。

    source 存在时交给数据源执行：SQLite 走文件级只读连接，MySQL 走
    会话级 READ ONLY + 只读账号，上层拿到的结构完全一致。

    这里是「工作流」和「ReAct」两条路径唯一的共同执行点，所以在这一层埋一个
    span：哪一次问答跑了什么 SQL、返回几行、报了什么错，树上只有这一处是真的
    数字，不看模型说了什么。
    """
    with observability.span(
        "sql.execute", run_type="tool",
        inputs={"sql": sql, "row_limit": row_limit},
    ) as rec:
        if source is not None:
            cols, rows = source.execute(sql, limit=row_limit, timeout=timeout)
        else:
            conn = readonly_connection(db_path)
            try:
                conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
                cur = conn.execute(sql)
                cols = [c[0] for c in cur.description] if cur.description else []
                fetched = cur.fetchmany(row_limit)
                rows = [dict(zip(cols, r)) for r in fetched]
            finally:
                conn.close()
        rec.log(columns=cols, row_count=len(rows), sql=sql)
        return cols, rows
