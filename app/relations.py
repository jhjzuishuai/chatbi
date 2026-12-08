# -*- coding: utf-8 -*-
"""表关系的四个来源：人工声明 → 建表语句 → 日志统计 → 元数据推断。

为什么要把来源分层
------------------
外键缺失的库（业务 MySQL、Hive、ClickHouse、数仓）里，「按列名猜」是最弱的一环：
列名会骗人（user_id 可能指用户，也可能指操作人），猜错又不报错——SQL 照样出数，
只是数字悄悄错了。所以有证据的来源排在猜测前面，并且每条关系都带出处与支持次数，
让模型和人都能一眼看出「这条能信到什么程度」。

四层的优先级（高 → 低）
- manual      人工上传的 relations.md：人写的，直接确认，不做可靠性过滤
- ddl         上传的建表语句里的 FOREIGN KEY：设计意图，通常与线上库一致
- foreign_key 库里真有的外键约束
- log         从历史 SQL（审计日志）里统计出来的 JOIN 字段对，带出现次数
- inferred    按 xxx_id 命名猜 + 拿数据验证，最后一位

优先级只决定「同一个字段对归谁」，不决定「要不要」：上层写过之后，
下层对同一个字段对只贡献证据（支持次数），不再另立一条关系。
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 通用工具

_ALIAS_STOP = {
    "on", "where", "group", "order", "limit", "having", "union", "join",
    "inner", "left", "right", "full", "cross", "natural", "using", "outer",
    "set", "values", "select", "as", "and", "or", "not", "straight_join",
    "lateral", "offset", "from",
}

_IDENT = r"[A-Za-z_][\w$]*"


def _clean_ident(value: str) -> str:
    return str(value or "").strip().strip("`\"[]")


# ---------------------------------------------------------------- 人工声明

_ARROWS = ("->", "=>", "→", "-->")
_REVERSE_ARROWS = ("<-", "⇐", "←")


@dataclass
class RelationHints:
    """一次索引构建用到的全部「外部证据」。"""

    manual: list[dict] = field(default_factory=list)
    ddl: list[dict] = field(default_factory=list)
    log: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.manual or self.ddl or self.log)


def parse_manual(text: str) -> list[dict]:
    """解析人工关系文件。一行一条，`#` 之后是备注。

    支持四种写法（箭头方向表示「谁指向谁」）：
        order_items.order_id -> orders.id      一对多
        orders.id <- order_items.order_id      一对多    （反向写法）
        orders.customer_id => customers.id              （省略基数）
        orders.customer_id -> customers.id  多对一  # 客户
    """
    out: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("//"):
            continue
        left = right = ""
        reversed_pair = False
        for arrow in _ARROWS + _REVERSE_ARROWS:
            if arrow in line:
                left, right = line.split(arrow, 1)
                reversed_pair = arrow in _REVERSE_ARROWS
                break
        if not left or not right:
            continue
        tokens = right.split()
        if not tokens:
            continue
        right = tokens[0]
        if not re.fullmatch(rf"{_IDENT}\.{_IDENT}", left.strip()) or \
                not re.fullmatch(rf"{_IDENT}\.{_IDENT}", right):
            continue
        a_table, a_col = (_clean_ident(x) for x in left.strip().split(".", 1))
        b_table, b_col = (_clean_ident(x) for x in right.split(".", 1))
        if reversed_pair:
            child, parent = (b_table, b_col), (a_table, a_col)
        else:
            child, parent = (a_table, a_col), (b_table, b_col)
        key = (child[0].lower(), child[1].lower(), parent[0].lower(), parent[1].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "child": child[0], "child_col": child[1],
            "parent": parent[0], "parent_col": parent[1],
        })
    return out


# ---------------------------------------------------------------- 建表语句

_CREATE_RE = re.compile(
    rf"create\s+table\s+(?:if\s+not\s+exists\s+)?[`\"\[]?({_IDENT})[`\"\]]?\s*\(",
    re.IGNORECASE,
)
_FK_RE = re.compile(
    rf"foreign\s+key\s*\(\s*[`\"\[]?({_IDENT})[`\"\]]?\s*\)\s*"
    rf"references\s+[`\"\[]?({_IDENT})[`\"\]]?\s*\(\s*[`\"\[]?({_IDENT})[`\"\]]?\s*\)",
    re.IGNORECASE,
)
_INLINE_REF_RE = re.compile(
    rf"^\s*[`\"\[]?({_IDENT})[`\"\]]?\s+[^,]*?\breferences\s+"
    rf"[`\"\[]?({_IDENT})[`\"\]]?\s*\(\s*[`\"\[]?({_IDENT})[`\"\]]?\s*\)",
    re.IGNORECASE,
)


def _split_top_level(body: str) -> list[str]:
    """按顶层逗号切开建表语句体，避免把 decimal(10,2) 切碎。"""
    parts, buf, depth = [], [], 0
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def parse_ddl(text: str) -> list[dict]:
    """从建表语句里抽外键。

    两种都认：表级 `FOREIGN KEY (a) REFERENCES t(b)` 和列级 `a INT REFERENCES t(b)`。
    没有外键的建表语句也允许上传——这时它至少能补上「库里没权限看的字段注释」，
    不过本函数只负责关系，别的不做。
    """
    raw = str(text or "")
    out: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    for m in _CREATE_RE.finditer(raw):
        table = _clean_ident(m.group(1))
        start = m.end()
        depth, end = 1, start
        while end < len(raw) and depth:
            if raw[end] == "(":
                depth += 1
            elif raw[end] == ")":
                depth -= 1
            end += 1
        body = raw[start:end - 1] if depth == 0 else raw[start:]
        for stmt in _split_top_level(body):
            hit = _FK_RE.search(stmt) or _INLINE_REF_RE.match(stmt)
            if not hit:
                continue
            child_col, parent, parent_col = (_clean_ident(g) for g in hit.groups())
            key = (table.lower(), child_col.lower(), parent.lower(), parent_col.lower())
            if key in seen or table.lower() == parent.lower():
                continue
            seen.add(key)
            out.append({
                "child": table, "child_col": child_col,
                "parent": parent, "parent_col": parent_col,
            })
    return out


# ---------------------------------------------------------------- 日志统计

# FROM 子句的结束位置：遇到这些关键字就说明「表清单说完了」
_FROM_SEG = re.compile(
    r"\bfrom\b(.*?)(?=\b(?:where|group|order|having|limit|union|on|join|using)\b|\)|$)",
    re.IGNORECASE | re.DOTALL,
)
_SEG_REF = re.compile(
    rf"(?:^|,)\s*[`\"\[]?({_IDENT})[`\"\]]?(?:\s+(?:as\s+)?[`\"\[]?({_IDENT})[`\"\]]?)?",
    re.IGNORECASE,
)
_JOIN_REF = re.compile(
    rf"\bjoin\s+[`\"\[]?({_IDENT})[`\"\]]?(?:\s+(?:as\s+)?[`\"\[]?({_IDENT})[`\"\]]?)?",
    re.IGNORECASE,
)
_EQ_RE = re.compile(rf"\b({_IDENT})\s*\.\s*({_IDENT})\s*=\s*({_IDENT})\s*\.\s*({_IDENT})\b")
_USING_RE = re.compile(rf"\busing\s*\(\s*({_IDENT}(?:\s*,\s*{_IDENT})*)\s*\)", re.IGNORECASE)

_JOIN_SQL = re.compile(r"\bjoin\b", re.IGNORECASE)


def _remember(out: dict[str, str], table: str, alias: str) -> None:
    table = _clean_ident(table)
    alias = _clean_ident(alias or "")
    if not table or table.lower() in _ALIAS_STOP:
        return
    out.setdefault(table.lower(), table)
    if alias and alias.lower() not in _ALIAS_STOP:
        out.setdefault(alias.lower(), table)


def _alias_map(sql: str) -> dict[str, str]:
    """别名 → 表名。

    分两遍读表引用：
    - `FROM a x, b y` 这种逗号列表（老式写法，审计日志里真的有）；
    - `JOIN t alias`。

    别名本身也可能是关键字（`FROM orders JOIN ...` 里的 JOIN 会被正则误当别名），
    所以统一过一遍停用词表；子查询的别名（`FROM (SELECT ...) x`）读不到表名，
    相关字段对自然被丢掉，不会污染统计。
    """
    out: dict[str, str] = {}
    for seg in _FROM_SEG.finditer(sql):
        for m in _SEG_REF.finditer(seg.group(1)):
            _remember(out, m.group(1), m.group(2) or "")
    for m in _JOIN_REF.finditer(sql):
        _remember(out, m.group(1), m.group(2) or "")
    return out


def _ordered_refs(sql: str) -> list[tuple[int, str]]:
    """按出现顺序列出表引用（含位置），USING 需要知道「最近的前一张表」。"""
    refs: list[tuple[int, str]] = []
    for seg in _FROM_SEG.finditer(sql):
        for m in _SEG_REF.finditer(seg.group(1)):
            table = _clean_ident(m.group(1))
            if table.lower() in _ALIAS_STOP:
                continue
            refs.append((seg.start(1) + m.start(), table))
    for m in _JOIN_REF.finditer(sql):
        table = _clean_ident(m.group(1))
        if table.lower() in _ALIAS_STOP:
            continue
        refs.append((m.start(), table))
    refs.sort()
    return refs


def mine_sql(sql: str) -> list[tuple[str, str, str, str]]:
    """从一条 SQL 里抽「被 ON 连接的字段对」。

    只认「两个字段相等」这种最可靠的信号，不猜别名的语义；
    同一条 SQL 里重复出现的同一对只算一次（避免一个大 CROSS JOIN 刷分）。
    """
    aliases = _alias_map(sql)
    if len(aliases) < 2:
        return []
    pairs: list[tuple[str, str, str, str]] = []
    seen: set[tuple] = set()

    def add(t1: str, c1: str, t2: str, c2: str) -> None:
        t1 = aliases.get(t1.lower(), "")
        t2 = aliases.get(t2.lower(), "")
        if not t1 or not t2 or t1.lower() == t2.lower():
            return
        key = tuple(sorted([(t1.lower(), c1.lower()), (t2.lower(), c2.lower())]))
        if key in seen:
            return
        seen.add(key)
        pairs.append((t1, c1, t2, c2))

    # 先抽 ON / WHERE 里的等值连接，再把 USING 从句从原文里抹掉，避免重复计数
    for m in _EQ_RE.finditer(_USING_RE.sub(" ", sql)):
        add(m.group(1), _clean_ident(m.group(2)), m.group(3), _clean_ident(m.group(4)))

    # USING (col)：两侧列名相同，父表取 JOIN 前最近的一张表
    refs = _ordered_refs(sql)
    for m in _USING_RE.finditer(sql):
        before = [t for pos, t in refs if pos < m.start()]
        if len(before) < 2:
            continue
        parent, child = before[-2], before[-1]
        for col in m.group(1).split(","):
            add(parent, _clean_ident(col), child, _clean_ident(col))
    return pairs


def mine_sqls(sqls: list[str], min_support: int = 2) -> list[dict]:
    """统计历史 SQL 里的 JOIN 字段对，返回出现次数 ≥ min_support 的那些。"""
    counts: dict[tuple, int] = {}
    names: dict[tuple, tuple] = {}
    for sql in sqls:
        if not sql or not _JOIN_SQL.search(sql):
            continue
        for t1, c1, t2, c2 in mine_sql(sql):
            key = tuple(sorted([(t1.lower(), c1.lower()), (t2.lower(), c2.lower())]))
            counts[key] = counts.get(key, 0) + 1
            names.setdefault(key, (t1, c1, t2, c2))
    out: list[dict] = []
    for key, n in counts.items():
        if n < max(1, int(min_support)):
            continue
        t1, c1, t2, c2 = names[key]
        out.append({"a": t1, "a_col": c1, "b": t2, "b_col": c2, "support": n})
    out.sort(key=lambda r: -r["support"])
    return out


def read_audit_sqls(audit_path: str | Path | None, limit: int = 500,
                    dataset: str | None = None) -> list[str]:
    """读审计库里「真正跑成功过」的 SQL。

    只取 status='ok'：被拦下来的、语法错的那批 SQL 连表名都不一定对，
    拿它们统计 JOIN 会把错误关系写进索引。

    按数据集过滤：不同库的同名表（orders / customers）长得一样但含义可能不同，
    混着统计会把 A 库的关系搬到 B 库。老记录没有 dataset 列，按空值一并纳入
    ——这部分只能靠「表与字段都存在 + 孤儿率」二次验证兜底。
    """
    if not audit_path:
        return []
    p = Path(audit_path)
    if not p.exists():
        return []
    try:
        conn = sqlite3.connect(str(p))
    except sqlite3.Error:
        return []
    where = "status='ok' AND sql IS NOT NULL AND TRIM(sql) <> ''"
    args: list = []
    if dataset:
        where += " AND (dataset IS NULL OR dataset='' OR dataset=?)"
        args.append(dataset)
    args.append(max(1, int(limit)))
    try:
        rows = conn.execute(
            f"SELECT sql FROM audit_events WHERE {where} ORDER BY id DESC LIMIT ?",
            tuple(args),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [str(r[0]) for r in rows if r and r[0]]


# ---------------------------------------------------------------- 装配

def relations_file(notes_path: str | Path | None) -> Path | None:
    """人工关系文件与口径文件放同一目录，命名固定。"""
    if not notes_path:
        return None
    return Path(notes_path).parent / "relations.md"


def ddl_file(notes_path: str | Path | None) -> Path | None:
    if not notes_path:
        return None
    return Path(notes_path).parent / "schema.sql"


def load_hints(
    notes_path: str | Path | None,
    audit_path: str | Path | None = None,
    min_support: int = 2,
    mining: bool = True,
    log_sqls: list[str] | None = None,
    dataset: str | None = None,
) -> RelationHints:
    """读三份外部证据；任何一份缺失或读失败都只跳过它自己。"""
    hints = RelationHints()
    manual_path = relations_file(notes_path)
    if manual_path and manual_path.exists():
        try:
            hints.manual = parse_manual(manual_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    ddl_path = ddl_file(notes_path)
    if ddl_path and ddl_path.exists():
        try:
            hints.ddl = parse_ddl(ddl_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    if mining:
        sqls = (log_sqls if log_sqls is not None
                else read_audit_sqls(audit_path, dataset=dataset))
        hints.log = mine_sqls(sqls, min_support=min_support)
    return hints
