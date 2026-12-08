# -*- coding: utf-8 -*-
"""SQL 聚合风险静态分析：在执行之前判断「这条 SQL 算出来的数可不可信」。

为什么必须有这一层
------------------
Text-to-SQL 最危险的错误不是语法错（那会被拦住并自纠），而是
「语法完全正确、能跑出结果、数字悄悄翻倍」。例如：

    SELECT SUM(o.amount) FROM orders o JOIN order_items i ON o.id = i.order_id

一单两条明细，订单金额就被累加两次；没有明细的订单又被 INNER JOIN 丢掉。
两个方向的误差还会互相抵消，所以「对比 JOIN 前后行数」这种办法根本发现不了
（实测 12 单 JOIN 后只剩 11 行，看起来完全正常）。

本模块不靠行数，靠关系方向：
  已知 orders(一) ← order_items(多)，若被聚合的字段属于「一」方，
  且 SQL 里把「多」方 JOIN 了进来，则聚合结果必然被放大 —— 直接判定高危。

丢行有两个来源，方向相反，必须分开判：
  ① 父表行没有子记录（orders 里没有明细的订单）→ 靠 coverage 判断；
  ② 子表的外键列本身为空（散客订单的 customer_id、线上订单的 employee_id），
     这类行在 JOIN 条件上永远匹配不上，INNER JOIN 必然丢掉。
     ② 不看覆盖率，只看「这一列到底有多少行是 NULL」——必须执行一次 COUNT。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# SQL 关键字，用来避免把 ON / WHERE 之类误认成表别名
_RESERVED = {
    "on", "where", "group", "order", "limit", "having", "inner", "left",
    "right", "full", "cross", "natural", "join", "union", "using", "as",
    "set", "select", "from", "and", "or", "not", "offset", "straight_join",
    "lateral",
}

_TABLE_ALIAS_RE = re.compile(
    r"\b(?:from|join)\s+([`\"\[]?[A-Za-z_][\w$]*[`\"\]]?)"
    r"(?:\s+(?:as\s+)?([A-Za-z_][\w$]*))?",
    re.IGNORECASE,
)
_AGG_RE = re.compile(
    r"\b(sum|avg|count|min|max)\s*\(\s*(distinct\s+)?"
    r"(?:([A-Za-z_][\w$]*)\.)?([A-Za-z_][\w$]*|\*)\s*\)",
    re.IGNORECASE,
)
_JOIN_RE = re.compile(r"\bjoin\b", re.IGNORECASE)


@dataclass
class Warning_:
    code: str
    level: str          # high | medium
    message: str
    suggestion: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code, "level": self.level,
            "message": self.message, "suggestion": self.suggestion,
        }


@dataclass
class Aggregation:
    func: str
    column: str
    qualifier: str = ""
    distinct: bool = False
    owner: str | None = None   # 该字段所属的表（解析得出）

    @property
    def is_reducer(self) -> bool:
        """SUM/AVG 一定受行数影响；COUNT 只有在不去重时才受影响。"""
        if self.func in ("sum", "avg"):
            return True
        return self.func == "count" and not self.distinct and self.column != "*"


@dataclass
class Analysis:
    level: str = "none"
    warnings: list[Warning_] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)
    aggregations: list[Aggregation] = field(default_factory=list)

    @property
    def risky(self) -> bool:
        return any(w.level == "high" for w in self.warnings)

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "risky": self.risky,
            "warnings": [w.to_dict() for w in self.warnings],
            "tables": self.tables,
            "aggregations": [
                {"func": a.func, "column": a.column, "table": a.owner}
                for a in self.aggregations
            ],
        }

    def summary(self) -> str:
        """给用户看的一行提示，直接拼进回答里。"""
        if not self.warnings:
            return ""
        lines = ["⚠️ 这条 SQL 存在口径风险："]
        for w in self.warnings:
            lines.append(f"- {w.message}")
            if w.suggestion:
                lines.append(f"  建议：{w.suggestion}")
        return "\n".join(lines)


def _unquote(name: str) -> str:
    return str(name or "").strip("`\"[] ")


def _parse_tables(sql: str) -> dict[str, str]:
    """返回 {别名或表名: 真实表名}，并过滤掉被误当成别名的关键字。"""
    alias_map: dict[str, str] = {}
    for m in _TABLE_ALIAS_RE.finditer(sql):
        table = _unquote(m.group(1))
        alias = _unquote(m.group(2)) if m.group(2) else ""
        if not table:
            continue
        alias_map[table] = table
        if alias and alias.lower() not in _RESERVED:
            alias_map[alias] = table
    return alias_map


def _resolve_owner(agg: Aggregation, alias_map: dict[str, str],
                   columns_of: dict[str, set[str]], tables: list[str]) -> str | None:
    """字段归属：优先看限定名，其次看在哪些表的列里存在。"""
    if agg.qualifier:
        return alias_map.get(agg.qualifier) or alias_map.get(agg.qualifier.lower())
    if agg.column == "*":
        return None
    low = agg.column.lower()
    hits = [t for t in tables if low in columns_of.get(t, set())]
    if len(hits) == 1:
        return hits[0]
    return None


def _inner_join_children(sql: str) -> set[str]:
    """找出「没有被 LEFT/RIGHT/CROSS 修饰」的 JOIN 目标表，也就是会丢行的那些。"""
    out: set[str] = set()
    for m in _JOIN_RE.finditer(sql):
        prefix = sql[max(0, m.start() - 24):m.start()].upper()
        if any(k in prefix for k in ("LEFT", "RIGHT", "CROSS", "NATURAL", "FULL")):
            continue
        tail = sql[m.end():m.end() + 60]
        mm = re.match(r"\s*([`\"\[]?[A-Za-z_][\w$]*[`\"\]]?)", tail)
        if mm:
            out.add(_unquote(mm.group(1)))
    return out


# ---------------------------------------------------------------- 空外键丢行
# 探测结果按「数据源 + 表 + 列」缓存：同一条会话里反复问同一类问题，不该每次都
# 去数一遍百万行。缓存的是「历史事实」，数据变了要重启或切数据集才会失效，
# 这对静态体检够用 —— 它只用来判断「有没有空值」，不是用来出业务数字。
_NULL_CACHE: dict[tuple[str, str, str], int] = {}
_NULL_CACHE_LIMIT = 512
_JOIN_EDGE_RE = re.compile(
    r"\b(from|join)\s+([`\"\[]?[A-Za-z_][\w$]*[`\"\]]?)", re.IGNORECASE
)


def _source_key(source) -> str:
    """缓存键里的数据源标识：能拿到文件路径/库名就用它，拿不到退化到对象身份。"""
    for attr in ("db_path", "database", "dsn", "path"):
        val = getattr(source, attr, None)
        if val:
            return f"{getattr(source, 'kind', '?')}:{val}"
    try:
        return source.fingerprint()
    except Exception:
        return f"{getattr(source, 'kind', '?')}:{id(source)}"


def _null_fk_rows(source, table: str, column: str) -> int | None:
    """数「这一列有多少行是 NULL」。查不动就返回 None——不知道的事不报。"""
    key = (_source_key(source), table.lower(), column.lower())
    if key in _NULL_CACHE:
        return _NULL_CACHE[key]
    sql = (
        f"SELECT COUNT(*) AS n FROM {source.quote(table)} "
        f"WHERE {source.quote(column)} IS NULL"
    )
    try:
        _, rows = source.execute(sql, limit=1, timeout=2.0)
    except Exception:
        return None
    if not rows:
        return None
    try:
        n = int(next(iter(rows[0].values())))
    except (TypeError, ValueError, StopIteration):
        return None
    if len(_NULL_CACHE) >= _NULL_CACHE_LIMIT:
        _NULL_CACHE.clear()
    _NULL_CACHE[key] = n
    return n


def _join_edges(sql: str) -> list[tuple[str, str]]:
    """按出现顺序取出每个被关联的表：(连接方式, 表名)，方式为 from/inner/left/right…"""
    edges: list[tuple[str, str]] = []
    for m in _JOIN_EDGE_RE.finditer(sql):
        head = m.group(1).lower()
        table = _unquote(m.group(2))
        if not table:
            continue
        if head == "from":
            edges.append(("from", table))
            continue
        prefix = sql[max(0, m.start() - 24):m.start()].upper()
        kind = "inner"
        for k in ("LEFT", "RIGHT", "FULL", "CROSS", "NATURAL"):
            if k in prefix:
                kind = k.lower()
                break
        edges.append((kind, table))
    return edges


def _loses_null_fk_rows(sql: str, parent: str, child: str) -> bool:
    """外键为空的行会不会因为这次关联被丢掉。

    - INNER JOIN：两张表都只保留匹配上的行，空外键永远匹配不上 → 丢；
    - LEFT JOIN：右表是「不保留」的那侧，child 在右边 → 丢；
    - child 在最左侧（FROM 主表）且用 LEFT JOIN 带上 parent → 不丢。
    """
    edges = _join_edges(sql)
    if not edges or not parent or not child:
        return False
    left = {edges[0][1]} if edges[0][0] == "from" else set()
    for kind, table in edges[1:]:
        if kind == "inner" and table in (parent, child) and (left & {parent, child}):
            return True
        if kind == "left" and table == child and parent in left:
            return True
        if kind == "right" and table == parent and child in left:
            return True
        left.add(table)
    return False


def analyze_sql(sql: str, source, relations: list | None = None) -> Analysis:
    """静态分析一条 SELECT，返回风险清单。不执行查询、不改动数据。"""
    text = str(sql or "")
    result = Analysis()
    if not text:
        return result

    alias_map = _parse_tables(text)
    tables = sorted(set(alias_map.values()))
    result.tables = tables

    if relations is None:
        try:
            relations = source.relations()
        except Exception:
            relations = []

    try:
        columns_of = {
            t: {c.name.lower() for c in source.columns(t)} for t in tables
        }
        nullable_of = {
            t: {c.name.lower(): bool(c.nullable) for c in source.columns(t)}
            for t in tables
        }
    except Exception:
        columns_of = {}
        nullable_of = {}

    aggs: list[Aggregation] = []
    for m in _AGG_RE.finditer(text):
        func = m.group(1).lower()
        distinct = bool(m.group(2))
        qualifier = _unquote(m.group(3)) if m.group(3) else ""
        column = _unquote(m.group(4))
        agg = Aggregation(func=func, column=column, qualifier=qualifier, distinct=distinct)
        agg.owner = _resolve_owner(agg, alias_map, columns_of, tables)
        aggs.append(agg)
    result.aggregations = aggs

    reducers = [a for a in aggs if a.is_reducer]
    joined = set(alias_map.values())
    inner_children = {c for c in _inner_join_children(text)}
    table_set = set(tables)

    # ---------- 规则 1：一对多 JOIN 后对「一」方字段做可累加聚合 ----------
    seen_fanout: set[tuple[str, str]] = set()
    for rel in relations:
        if not getattr(rel, "one_to_many", False):
            continue
        if not {rel.parent, rel.child} <= table_set:
            continue
        if rel.parent == rel.child:
            continue
        for agg in reducers:
            if agg.owner != rel.parent:
                continue
            key = (agg.column, rel.child)
            if key in seen_fanout:
                continue
            seen_fanout.add(key)
            if agg.func == "count":
                # 计数被放大的解法不是换 SUM，而是让计数对象唯一
                suggestion = (
                    f"改为 COUNT(DISTINCT {rel.parent}.{rel.parent_col})，"
                    f"避免明细行把主表记录数放大。"
                )
            elif agg.column.lower() in columns_of.get(rel.child, set()):
                suggestion = (
                    f"改用子表粒度汇总，例如 SUM({rel.child}.{agg.column})；"
                    f"或先按 {rel.parent} 主键聚合到一行，再与 {rel.child} 关联。"
                )
            else:
                suggestion = (
                    f"先按 {rel.parent} 主键做子查询聚合成一行，再与 {rel.child} 关联。"
                )
            result.warnings.append(Warning_(
                code="fanout_aggregate",
                level="high",
                message=(
                    f"`{agg.func.upper()}({agg.column})` 取的是「一」方表 {rel.parent} 的字段，"
                    f"但 SQL 关联了「多」方表 {rel.child}"
                    f"（1 条 {rel.parent} 记录约对应 {rel.avg_children:g} 条 {rel.child} 记录），"
                    f"同一行会被重复累加，结果偏大。"
                ),
                suggestion=suggestion,
            ))

    # ---------- 规则 2：INNER JOIN 丢掉没有子记录的主表行 ----------
    for rel in relations:
        if not getattr(rel, "one_to_many", False):
            continue
        if rel.child not in inner_children:
            continue
        if not {rel.parent, rel.child} <= table_set:
            continue
        coverage = getattr(rel, "coverage", 1.0)
        if coverage >= 0.999:
            continue
        missing = rel.parent_total - rel.covered_parents
        result.warnings.append(Warning_(
            code="inner_join_loss",
            level="medium",
            message=(
                f"{rel.parent} 共 {rel.parent_total} 行，其中 {missing} 行在 "
                f"{rel.child} 里没有对应记录，当前 INNER JOIN 会把这 {missing} 行整体丢掉，"
                f"统计口径偏小。"
            ),
            suggestion=f"改用 LEFT JOIN {rel.child}，或确认业务上是否本就该排除这些记录。",
        ))

    # ---------- 规则 2b：子表外键为空的行，JOIN 之后被整条丢掉 ----------
    # 规则 2 看「父表行没有子记录」；这条看反方向：散客订单的 customer_id、
    # 线上订单的 employee_id 本身就是 NULL，JOIN 条件永远匹配不上。金额会偏小，
    # 但 SQL 不报错、行数也不一定看得出异常，属于典型的静默错误。
    for rel in relations:
        if not getattr(rel, "one_to_many", False):
            continue
        if rel.parent == rel.child:
            continue
        child_col = str(getattr(rel, "child_col", "") or "").strip()
        if not child_col:
            continue
        if not {rel.parent, rel.child} <= table_set:
            continue
        low = child_col.lower()
        # 关系可能是按 xxx_id 猜出来的，列名必须真在这张表里才敢下结论
        if low not in columns_of.get(rel.child, set()):
            continue
        # 元数据写着 NOT NULL 就不用去数了（省一次全表扫）
        if nullable_of and not nullable_of.get(rel.child, {}).get(low, False):
            continue
        if not _loses_null_fk_rows(text, rel.parent, rel.child):
            continue
        nulls = _null_fk_rows(source, rel.child, child_col)
        if not nulls:
            continue
        total = getattr(rel, "child_total", 0) or 0
        share = f"，占该表 {nulls / total:.1%}" if total else ""
        result.warnings.append(Warning_(
            code="null_foreign_key_loss",
            level="medium",
            message=(
                f"{rel.child} 有 {nulls} 行 {child_col} 为空{share}，"
                f"这些行在关联 {rel.parent} 时永远匹配不上，"
                f"当前写法会把它们整条丢掉，统计结果偏小。"
            ),
            suggestion=(
                f"改用 LEFT JOIN {rel.parent}；若业务上本就只统计有{child_col}的记录，"
                f"请显式写 WHERE {rel.child}.{child_col} IS NOT NULL，并在回答里说明这个口径。"
            ),
        ))

    # ---------- 规则 3：聚合字段在多张表同名，未限定表名 ----------
    for agg in reducers:
        if agg.owner is not None or agg.column == "*":
            continue
        low = agg.column.lower()
        owners = [t for t in tables if low in columns_of.get(t, set())]
        if len(owners) > 1:
            result.warnings.append(Warning_(
                code="ambiguous_column",
                level="high",
                message=(
                    f"`{agg.func.upper()}({agg.column})` 未指明表名，而 "
                    f"{'、'.join(owners)} 都有 {agg.column} 字段，无法确定按哪张表的口径计算。"
                ),
                suggestion=f"显式写出表名，例如 {agg.func.upper()}({owners[0]}.{agg.column})。",
            ))

    levels = [w.level for w in result.warnings]
    result.level = "high" if "high" in levels else ("medium" if "medium" in levels else "none")
    return result
