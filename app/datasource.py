# -*- coding: utf-8 -*-
"""数据源抽象层：把「读表结构 / 探测表间关系 / 语法预检 / 只读执行」与具体数据库解耦。

为什么需要这一层
----------------
文件导入（CSV/JSON → 建一个 SQLite 库）拿到的只是数据快照，真实用法是直连业务库。
SQLite 与 MySQL 在方言、元数据来源、只读保障上完全不同，把差异收敛到本模块后，
上层的索引构建、SQL 生成、安全校验与 Agent 编排都不必感知底层到底是什么库。

关系探测为什么不能只读外键
--------------------------
现实中的业务库经常不建外键（本项目内置的五表零售库就一个外键都没有）。
因此这里用「命名约定生成候选 + 真实数据验证」两步：
1. 看到 xxx_id 就去找有没有 xxx / xxxs 表、它有没有 id 主键；
2. 真去查一遍数据——外键值能否在父表里找到（孤儿行）、覆盖了多少父行（覆盖率）、
   平均一个父对应几个子（基数）。

只有验证通过的关系才写进索引。这一步是「防止把两张表的金额算成一张」的前提：
不知道谁是「一」、谁是「多」，就没有任何依据判断一次 SUM 是否被 JOIN 放大。
"""
from __future__ import annotations

import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .db import readonly_connection

# 探测保护：表特别多、表特别大时全表聚合会很慢，超过阈值就跳过并如实标注
MAX_PROBE_TABLES = 60
MAX_PROBE_ROWS = 2_000_000

# 金额 / 数量类字段的命名特征。必须按「下划线分隔的单词」匹配，不能用子串匹配：
# country_id 里含有 count，用子串判断会把它误认成数量字段（实测 sakila 踩过）。
MONEY_HINTS = frozenset({
    "amount", "price", "cost", "total", "revenue", "sales", "gmv", "fee",
    "paid", "income", "profit", "discount", "tax", "qty",
    "quantity", "count", "num", "sum", "value", "balance",
})
_DELIM_RE = re.compile(r"[^a-z0-9]+")
# 连写形式（totalamount / unitprice）用后缀兜底，仍不做任意位置的子串包含判断
_METRIC_SUFFIXES = ("amount", "price", "revenue", "gmv", "qty")


def is_metric_column(name: str) -> bool:
    low = str(name or "").lower()
    if any(t in MONEY_HINTS for t in _DELIM_RE.split(low) if t):
        return True
    return any(low.endswith(s) for s in _METRIC_SUFFIXES)


_ID_SUFFIX_RE = re.compile(r"^(?P<base>.+?)_id$", re.IGNORECASE)

# ---------------------------------------------------------------- 值域索引
# 只索引表结构时，用户问「A4复印纸质量最好的是哪一个」会失配：模型在上下文里
# 找不到「A4复印纸」这个实体，只能判越界——而它其实是 price.item 的取值。
# 所以在结构之外再索引一层「低基数文本列的取值」，让具体实体能对上字段。
# 判据刻意保守：值短（≤32 字）且不同取值少（≤20 种）才算枚举列，
# 正文/描述/全文这类长文本会被长度条件自动挡掉（实测 chunk.content 100+ 字被排除）。
MAX_VALUE_CARDINALITY = 20
MAX_VALUE_LEN = 32
VALUE_SAMPLE_LIMIT = 12
# 每张表只发一条 SQL：取回这么多行做样本，在本地判断哪几列是「可枚举短文本」。
# 旧做法是「每表每列一条 GROUP BY + LIMIT 21」，1000 张表 × 3 个文本列 ≈ 3000 次
# 往返；改成抽样后往返次数 = 表数，顺带省掉了每表一条 COUNT(*)。
VALUE_SAMPLE_ROWS = 5_000
# 取回时先按字符截断：正文列（几百上千字）只要前几十个字符就足够判定「太长、
# 不建值域」，没必要把整段正文拉回内存和网络。
VALUE_SAMPLE_CHARS = MAX_VALUE_LEN + 8
# 这些列不建值域：标识类没有检索价值，凭据类不该进索引
_VALUE_SKIP_HINTS = (
    "email", "mail", "password", "passwd", "pwd", "phone", "mobile",
    "url", "link", "path", "token", "uuid", "secret", "hash", "avatar",
)
_VALUE_TEXT_TYPES = ("char", "text", "enum", "set", "clob", "string")
# 高基数列不能一律按「名称列」声明：编码类（sku、门店编码、单号）是唯一标识，
# 该做等值匹配，写成 LIKE '%xx%' 只会拖慢查询还可能串行；而注释里根本没有
# 名称语义的列（备注、参数、JSON 串）连声明都不该写，纯属噪音。
_VALUE_IDENTIFIER_RE = re.compile(
    r"(code|_no$|^no$|_sn$|barcode|serial|sku|编码|编号|条码|单号)", re.IGNORECASE
)
_VALUE_NAME_RE = re.compile(
    r"(name|title|city|region|category|brand|channel|supplier|customer|store|product"
    r"|名称|地址|城市|地区|省份|品类|品牌|渠道|门店|供应商|客户|姓名)",
    re.IGNORECASE,
)


def declaration_kind(name: str, comment: str = "") -> str:
    """高基数列该按什么口径写进值域文档：identifier / high_card / skip。"""
    text = f"{name} {comment}"
    if _VALUE_IDENTIFIER_RE.search(text):
        return "identifier"
    if _VALUE_NAME_RE.search(text):
        return "high_card"
    return "skip"



def is_text_column(col_type: str) -> bool:
    low = str(col_type or "").lower()
    return any(k in low for k in _VALUE_TEXT_TYPES)


def _singular(word: str) -> str:
    """极简英文单数化，只覆盖常见业务表名；不追求语言学正确，够用即可。"""
    low = word.lower()
    if low.endswith("ies") and len(low) > 3:
        return low[:-3] + "y"
    if low.endswith(("ses", "xes", "zes", "ches", "shes")):
        return low[:-2]
    if low.endswith("s") and not low.endswith("ss"):
        return low[:-1]
    return low


@dataclass
class Column:
    name: str
    type: str
    comment: str = ""
    pk: bool = False
    nullable: bool = True

    def describe(self) -> str:
        parts = [f"{self.name}({self.type})"]
        if self.pk:
            parts.append("主键")
        if self.comment:
            parts.append(self.comment)
        return " ".join(parts)


@dataclass
class Relation:
    """一条表间关联：child.parent_col 指向 parent.parent_col。

    one_to_many=True 表示「一个 parent 行对应多个 child 行」，也就是 JOIN 后行数
    会被放大的那个方向。avg_children 是实测出来的平均子行数。

    origin / support 是「这条关系凭什么成立」：
    - manual      人工上传的 relations.md
    - ddl         上传的建表语句里的 FOREIGN KEY
    - foreign_key 库里真有的外键约束
    - log         历史 SQL 里这两个字段被 JOIN 过多少次（support 就是次数）
    - inferred    按 xxx_id 命名猜的，靠数据验证兜底
    """

    child: str
    parent: str
    child_col: str = ""
    parent_col: str = "id"
    one_to_many: bool = True
    avg_children: float = 1.0
    orphans: int = 0
    child_total: int = 0
    parent_total: int = 0
    covered_parents: int = 0
    origin: str = "inferred"  # manual | ddl | foreign_key | log | inferred
    support: int = 0          # 日志统计里这个字段对出现过几次（其他来源为 0）

    @property
    def coverage(self) -> float:
        """有多少比例的父行在子表里出现过。小于 1 说明 INNER JOIN 会丢父表数据。"""
        if not self.parent_total:
            return 1.0
        return round(self.covered_parents / self.parent_total, 3)

    @property
    def reliable(self) -> bool:
        """孤儿行太多说明命名撞车或数据脏，这种关系不写进索引误导模型。

        人工声明与建表语句属于「设计意图」，不因数据脏而被丢掉——脏数据是数据的问题，
        不是关系定义错了。推断出来的才需要过这道闸。
        """
        if self.origin in ("manual", "ddl"):
            return True
        if not self.child_total:
            return False
        return self.orphans / self.child_total <= 0.2

    @property
    def confidence(self) -> str:
        """三档：confirmed（有硬证据）/ high（验证过）/ medium（猜的但对得上）。

        模型看到分档才会区别对待：看到 confirmed 敢直接 JOIN，看到 medium 会先核对。
        这比「所有关系一视同仁」更能压住静默算错。
        """
        if self.origin in ("manual", "ddl", "foreign_key"):
            return "confirmed"
        if self.origin == "log":
            return "confirmed" if self.support >= 5 else "high"
        if self.support >= 3:
            return "high"
        if not self.child_total:
            return "medium"
        return "high" if self.orphans == 0 else "medium"

    @property
    def evidence(self) -> str:
        """给文档与前端看的一句话出处，例如「人工声明｜已确认」。"""
        label = {
            "manual": "人工声明", "ddl": "建表语句", "foreign_key": "真实外键",
            "log": "日志统计", "inferred": "命名推断",
        }.get(self.origin, self.origin)
        if self.support:
            label += f" {self.support} 条"
        mark = {"confirmed": "已确认", "high": "较可信", "medium": "待确认"}[
            self.confidence
        ]
        return f"{label}｜{mark}"

    def describe(self) -> str:
        if self.one_to_many:
            head = (f"{self.parent}.{self.parent_col} ← {self.child}.{self.child_col}："
                    f"一对多，1 条 {self.parent} 记录约对应 {self.avg_children:g} 条 "
                    f"{self.child} 记录")
        else:
            head = (f"{self.child}.{self.child_col} → {self.parent}.{self.parent_col}："
                    f"多对一，{self.child} 每行只指向 1 条 {self.parent} 记录")
        head += f"（{self.evidence}）"
        tail = ""
        if self.parent_total and self.coverage < 0.999:
            missing = self.parent_total - self.covered_parents
            tail = (f"；{self.parent_total} 条 {self.parent} 记录中只有 "
                    f"{self.covered_parents} 条在 {self.child} 出现过，"
                    f"用 INNER JOIN 会丢掉 {missing} 条")
        return head + tail


@dataclass
class ValueProfile:
    """一列的值域画像。

    为什么不能只有「枚举值列表」这一种结果：早期实现只要基数超过 20 就整列丢掉，
    结果商品名的 60 个取值一个都没进索引，模型既不知道这是一列名称、也没法判断
    「你说的这个商品库里到底有没有」。所以画像分三种：

    - enum       取值少且短，逐个列出（可能被 limit 截断，truncated 标出来）；
    - high_card  取值多的名称类列，不列值，只声明「这是名称列，用 LIKE 匹配」；
    - identifier 编码/单号类，声明「唯一标识，按等值匹配」，避免模型写 LIKE；
    - long_text  正文/描述类长文本，声明「不要拿它做精确匹配」。

    后三种不含具体取值，不参与「问具体名称」的召回，但都写进值域文档——
    多一句「匹配不到就是库里没有」，模型就不会把不存在的名称算成 0 交卷。
    """

    column: str
    comment: str = ""
    kind: str = "enum"          # enum | high_card | identifier | long_text
    values: list[str] = field(default_factory=list)
    distinct: int = 0           # 样本内不同取值数
    truncated: bool = False     # values 被 limit 截过，不是全部

    @property
    def enumerated(self) -> bool:
        return self.kind == "enum" and bool(self.values)


def as_value_profiles(samples) -> dict[str, ValueProfile]:
    """把「列名 → 取值列表」的旧写法归一成画像。

    历史上有两处调用方只传枚举值（测试、外部脚本），保留这个归一化就不用
    逼所有调用点一起改；传进来的已经是画像则原样返回。
    """
    out: dict[str, ValueProfile] = {}
    for name, item in (samples or {}).items():
        if isinstance(item, ValueProfile):
            out[name] = item
        else:
            vals = [str(v) for v in (item or [])]
            out[name] = ValueProfile(column=name, values=vals, distinct=len(vals))
    return out


class BaseSource:
    """数据源基类：定义上层依赖的最小接口，子类只实现「取元数据」和「跑 SQL」。"""

    kind = "base"
    dialect = "sqlite"

    # ------------------------------------------------------------ 子类实现
    def tables(self) -> list[str]:
        raise NotImplementedError

    def columns(self, table: str) -> list[Column]:
        raise NotImplementedError

    def declared_foreign_keys(self) -> dict[tuple[str, str], tuple[str, str]]:
        """数据库里显式声明的外键：{(child, child_col): (parent, parent_col)}。"""
        return {}

    def table_comment(self, table: str) -> str:
        return ""

    def execute(self, sql: str, limit: int = 200, timeout: float = 5.0
                ) -> tuple[list[str], list[dict[str, Any]]]:
        raise NotImplementedError

    def syntax_check(self, sql: str) -> tuple[bool, str]:
        raise NotImplementedError

    # ------------------------------------------------------------ 通用能力
    @property
    def label(self) -> str:
        return f"{self.kind}:{self.dialect}"

    def fingerprint(self) -> str:
        return f"{self.kind}:{self.label}"

    def profile(self) -> dict[str, list[Column]]:
        return {t: self.columns(t) for t in self.tables()}

    def row_count(self, table: str) -> int | None:
        """父表行数会在一轮关系探测里被反复问到，缓存一次避免重复全表计数。"""
        cache: dict[str, int | None] = self.__dict__.setdefault("_row_count_cache", {})
        if table in cache:
            return cache[table]
        try:
            _, rows = self.execute(f"SELECT COUNT(*) AS n FROM {self.quote(table)}", limit=1)
            n = int(list(rows[0].values())[0]) if rows else None
        except Exception:
            n = None
        cache[table] = n
        return n

    def quote(self, ident: str) -> str:
        return '"' + str(ident).replace('"', '""') + '"'

    @staticmethod
    def normalize_value(value: Any) -> Any:
        """把驱动专有类型收敛成可 JSON 化的基础类型。

        MySQL 的 SUM/DECIMAL 列返回 Decimal，datetime 列返回 datetime 对象：
        /query 交给 FastAPI 编码能过，但 SSE 里 json.dumps 只能靠 default=str
        兜成字符串，前端图表取数就变成 "12000" 而不是 12000。统一在这里转一次，
        两条出口拿到的类型才一致。
        """
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)
        if isinstance(value, datetime):
            return value.isoformat(sep=" ")
        if isinstance(value, (date, dtime)):
            return value.isoformat()
        if isinstance(value, (bytes, bytearray)):
            try:
                return bytes(value).decode("utf-8", "replace")
            except Exception:
                return str(value)
        return value

    @classmethod
    def normalize_rows(cls, cols: list[str], rows: list[tuple]) -> list[dict[str, Any]]:
        return [{c: cls.normalize_value(v) for c, v in zip(cols, row)} for row in rows]

    # ------------------------------------------------------------ 关系探测
    def relations(self, hints=None) -> list[Relation]:
        """四层来源合并：人工声明 → 建表语句 → 真实外键 → 日志统计 → 命名推断。

        上层写过同一个字段对之后，下层只往上叠加证据（支持次数），不再另立一条，
        所以「人工改了方向」不会被自动推断再覆盖回去。hints 为 None 时行为与旧版一致
        （只有外键 + 命名推断），这样既有调用与测试不需要改。
        """
        tables = self.tables()
        self.skipped_relations: list[str] = []
        if not tables:
            return []

        known = {t.lower(): t for t in tables}
        raw_cols = {t: self.columns(t) for t in tables}
        colmap = {t: {c.name.lower(): c.name for c in cs} for t, cs in raw_cols.items()}

        out: list[Relation] = []
        index: dict[tuple, Relation] = {}

        def pair_key(t1: str, c1: str, t2: str, c2: str) -> tuple:
            # 无序键：a.x = b.y 与 b.y = a.x 是同一条关系
            return tuple(sorted([(t1.lower(), c1.lower()), (t2.lower(), c2.lower())]))

        def resolve(table, col) -> tuple[str, str] | None:
            """把文件里写的表名/字段名对齐到当前库的真实大小写，找不到就返回 None。"""
            t = known.get(str(table or "").strip().lower())
            if not t:
                return None
            c = colmap.get(t, {}).get(str(col or "").strip().lower())
            return (t, c) if c else None

        def add(rel: Relation) -> Relation:
            key = pair_key(rel.child, rel.child_col, rel.parent, rel.parent_col)
            if key in index:
                kept = index[key]
                same_way = (kept.child.lower() == rel.child.lower()
                            and kept.child_col.lower() == rel.child_col.lower())
                if not same_way:
                    # 两个来源指向相反方向：以高优先级为准，但要留痕——
                    # 「人工写的和建表语句不一致」是值得人看的事实，不该静默吞掉
                    self.skipped_relations.append(
                        f"方向冲突：{kept.child}.{kept.child_col} -> "
                        f"{kept.parent}.{kept.parent_col}（{kept.origin}） vs "
                        f"{rel.child}.{rel.child_col} -> {rel.parent}.{rel.parent_col}"
                        f"（{rel.origin}），已按高优先级取值"
                    )
                kept.support = max(kept.support, rel.support)
                return kept
            index[key] = rel
            out.append(rel)
            return rel

        def build(child, child_col, parent, parent_col, origin, support=0) -> Relation:
            rel = self._measure(child, child_col, parent, parent_col, origin)
            if rel is None:
                # 表是空的或超出行数上限：结构信息仍然有用，退化成「无统计数据」的关系
                rel = Relation(child=child, parent=parent, child_col=child_col,
                               parent_col=parent_col, one_to_many=False,
                               avg_children=0.0, origin=origin)
            rel.support = support
            return rel

        def hint(label: str, child, child_col, parent, parent_col, origin, support=0):
            left, right = resolve(child, child_col), resolve(parent, parent_col)
            if not left or not right:
                self.skipped_relations.append(label)
                return None
            rel = build(*left, *right, origin, support)
            # 人工/建表语句给的是方向，基数仍要拿数据核一次：
            # 子表那一列如果唯一，就不可能是「一对多」，avg 算出来的 >1 只是反向统计的假象
            if self._col_unique(left[0], left[1]):
                rel.one_to_many = False
            return add(rel)

        hints = hints or None
        # ① 人工声明：人写的就不猜，允许与数据现状不一致（数据脏不等于定义错）
        for item in (getattr(hints, "manual", None) or []):
            hint(f"{item.get('child')}.{item.get('child_col')} -> "
                 f"{item.get('parent')}.{item.get('parent_col')}（人工声明）",
                 item.get("child"), item.get("child_col"),
                 item.get("parent"), item.get("parent_col"), "manual")
        # ② 建表语句：设计意图，通常比线上库更完整
        for item in (getattr(hints, "ddl", None) or []):
            hint(f"{item.get('child')}.{item.get('child_col')} -> "
                 f"{item.get('parent')}.{item.get('parent_col')}（建表语句）",
                 item.get("child"), item.get("child_col"),
                 item.get("parent"), item.get("parent_col"), "ddl")
        # ③ 库里真有的外键
        for (child, child_col), (parent, parent_col) in self.declared_foreign_keys().items():
            if child in colmap and parent in colmap:
                add(build(child, child_col, parent, parent_col, "foreign_key"))
        # ④ 历史 SQL 里真被 JOIN 过的字段对：方向靠数据判定，次数就是证据
        for item in (getattr(hints, "log", None) or []):
            left = resolve(item.get("a"), item.get("a_col"))
            right = resolve(item.get("b"), item.get("b_col"))
            if not left or not right:
                continue
            support = int(item.get("support") or 0)
            key = pair_key(*left, *right)
            if key in index:
                index[key].support = max(index[key].support, support)
                continue
            rel = self._oriented(*left, *right, origin="log", support=support)
            if rel and rel.reliable:
                add(rel)
        # ⑤ 命名推断补空缺（只补前四层都没覆盖到的列）
        limit = min(len(tables), MAX_PROBE_TABLES)
        for child in tables[:limit]:
            for col in raw_cols.get(child, []):
                hit = self._guess_parent(col.name, tables, child, raw_cols)
                if not hit:
                    continue
                parent, parent_col = hit
                if pair_key(child, col.name, parent, parent_col) in index:
                    continue
                rel = self._measure(child, col.name, parent, parent_col, "inferred")
                if rel and rel.reliable:
                    add(rel)
        return out

    def _oriented(self, t1: str, c1: str, t2: str, c2: str,
                  origin: str = "log", support: int = 0) -> Relation | None:
        """日志里的字段对没有方向，靠「这一列在各自表里唯不唯一」定谁是「一」。

        唯一的一侧是父表，会重复的一侧是子表——这是主外键关系的定义本身，
        比「平均子行数 > 1」更可靠：反向测平均子行数时两边都会大于 1，方向会判反。
        两侧都唯一 = 一对一；两侧都不唯一 = 多半是撞名（比如都叫 status），不采信。
        """
        if t1.lower() == t2.lower():
            return None  # 自关联暂不支持：Relation 目前按「两张表」建模
        u1, u2 = self._col_unique(t1, c1), self._col_unique(t2, c2)
        if u1 and not u2:
            child, parent = (t2, c2), (t1, c1)
        elif u2 and not u1:
            child, parent = (t1, c1), (t2, c2)
        elif u1 and u2:
            n1, n2 = self.row_count(t1) or 0, self.row_count(t2) or 0
            child, parent = ((t1, c1), (t2, c2)) if n1 >= n2 else ((t2, c2), (t1, c1))
        else:
            return None
        rel = self._measure(*child, *parent, origin)
        if rel is None:
            return None
        rel.support = support
        return rel

    def _col_unique(self, table: str, col: str) -> bool:
        """这一列在表内是否唯一（= 它像不像主键那一侧）。结果按表缓存。"""
        cache: dict[tuple[str, str], bool] = self.__dict__.setdefault(
            "_col_unique_cache", {}
        )
        key = (table.lower(), col.lower())
        if key in cache:
            return cache[key]
        q = self.quote
        sql = (f"SELECT COUNT(*) AS n, COUNT(DISTINCT {q(col)}) AS d "
               f"FROM {q(table)} WHERE {q(col)} IS NOT NULL")
        try:
            _, rows = self.execute(sql, limit=1, timeout=30.0)
        except Exception:
            cache[key] = False
            return False
        n = int(rows[0].get("n") or 0) if rows else 0
        d = int(rows[0].get("d") or 0) if rows else 0
        cache[key] = bool(n and n == d)
        return cache[key]

    @staticmethod
    def _primary_key(cols: list[Column]) -> str | None:
        """单列主键才可用于单列关联；复合主键这里直接放弃，宁缺勿错。"""
        pks = [c.name for c in cols if c.pk]
        return pks[0] if len(pks) == 1 else None

    @classmethod
    def _guess_parent(
        cls, col_name: str, tables: list[str], child: str,
        cols: dict[str, list[Column]],
    ) -> tuple[str, str] | None:
        """按 xxx_id 命名猜父表，并用父表真实主键作为关联列。

        注意不能假设父表主键一定叫 id：sakila 这类库用的是 actor_id / film_id，
        硬编码 "id" 会让命名推断整条路径失效。
        """
        m = _ID_SUFFIX_RE.match(col_name or "")
        if not m:
            return None
        base = m.group("base").lower()
        if not base or base == "id":
            return None
        candidates = {base, base + "s", base + "es"}
        ordered = [t for t in tables if t != child and t.lower() in candidates]
        ordered += [
            t for t in tables
            if t != child and t not in ordered and _singular(t) == base
        ]
        for t in ordered:
            pk = cls._primary_key(cols.get(t, []))
            if pk:
                return t, pk
        # 父表没有单列主键时，退化为「父表单数_id」约定
        for t in ordered:
            guess = f"{_singular(t)}_id"
            if any(c.name.lower() == guess for c in cols.get(t, [])):
                return t, guess
        return None

    def _measure(self, child: str, child_col: str, parent: str,
                 parent_col: str, origin: str) -> Relation | None:
        """用一条聚合 SQL 同时拿到总数、不同父数、孤儿数。

        用 LEFT JOIN 而不是 EXISTS：外键列通常有索引，一次 JOIN 扫完即可，
        EXISTS 会对每一行触发一次子查询，在 sakila 这种库上慢一个数量级。
        """
        q = self.quote
        sql = (
            f"SELECT COUNT(*) AS total, "
            f"COUNT(DISTINCT c.{q(child_col)}) AS distinct_fk, "
            f"SUM(CASE WHEN c.{q(child_col)} IS NOT NULL AND p.{q(parent_col)} IS NULL "
            f"THEN 1 ELSE 0 END) AS orphans "
            f"FROM {q(child)} c "
            f"LEFT JOIN {q(parent)} p ON p.{q(parent_col)} = c.{q(child_col)}"
        )
        try:
            _, rows = self.execute(sql, limit=1, timeout=30.0)
        except Exception:
            return None
        if not rows:
            return None
        total = int(rows[0].get("total") or 0)
        distinct_fk = int(rows[0].get("distinct_fk") or 0)
        orphans = int(rows[0].get("orphans") or 0)
        if total == 0:
            return None
        # 整列都是 NULL 时 COUNT(DISTINCT) 得 0，此时覆盖率没有意义：
        # sakila 的 film.original_language_id 就属于这种情况，硬算会得出
        # 「6 个 language 一个都没被引用」这种误导性结论。
        if distinct_fk == 0:
            return None
        if total > MAX_PROBE_ROWS:
            return None
        parent_total = self.row_count(parent) or 0
        avg = total / distinct_fk if distinct_fk else 0.0
        return Relation(
            child=child, parent=parent, child_col=child_col, parent_col=parent_col,
            one_to_many=avg > 1.05,
            avg_children=round(avg, 2),
            orphans=orphans,
            child_total=total,
            parent_total=parent_total,
            covered_parents=distinct_fk,
            origin=origin,
        )

    # ------------------------------------------------------------ 金额字段冲突
    def money_fields(self) -> dict[str, list[tuple[str, str]]]:
        """把「同一个字段名出现在多张表」的情况挑出来。

        例：orders.amount 与 order_items.amount 同名但粒度不同（订单级 / 明细级），
        JOIN 之后混着求和就会重复计算。
        """
        groups: dict[str, list[tuple[str, str]]] = {}
        for table, cols in self.profile().items():
            for col in cols:
                if is_metric_column(col.name):
                    groups.setdefault(col.name.lower(), []).append((table, col.type))
        return {k: v for k, v in groups.items() if len({t for t, _ in v}) > 1}

    # ------------------------------------------------------------ 索引文档
    @staticmethod
    def brief_relation(rel: Relation) -> str:
        """结构文档里用的紧凑说法，比 describe() 短，避免单条文档过长。

        带上证据尾注（人工声明 / 日志 41 条 / 命名推断）：结构文档是模型唯一必读的
        上下文，出处写在这里，模型才知道哪条能直接连、哪条要先核对。
        """
        if rel.one_to_many:
            text = (f"{rel.parent}.{rel.parent_col} 一对多关联 {rel.child}.{rel.child_col}"
                    f"（1 条 {rel.parent} 记录约对应 {rel.avg_children:g} 条 {rel.child} 记录）")
        else:
            text = f"{rel.child}.{rel.child_col} 指向 {rel.parent}.{rel.parent_col}（多对一）"
        return f"{text}［{rel.evidence}］"

    @staticmethod
    def relations_by_table(relations: list[Relation]) -> dict[str, list[Relation]]:
        """按表归并关系，让「检索到这张表」时必定带出它参与的关系。"""
        out: dict[str, list[Relation]] = {}
        for rel in relations:
            out.setdefault(rel.parent, []).append(rel)
            out.setdefault(rel.child, []).append(rel)
        return out

    # ------------------------------------------------------------ 值域采样
    @staticmethod
    def _skip_value_column(col: Column) -> bool:
        """哪些列不值得建值域索引：非文本、主键/外键、凭据与链接类。"""
        if not is_text_column(col.type):
            return True
        low = (col.name or "").lower()
        if low == "id" or low.endswith("_id") or col.pk:
            return True
        return any(h in low for h in _VALUE_SKIP_HINTS)

    def value_sample_columns(self, table: str) -> list[Column]:
        """哪些列值得采值域：文本、非主键/外键、非凭据类。

        只读元数据、不发业务 SQL，所以可以在主线程一次性为所有表算好，
        再交给采样阶段并发执行（元数据缓存不会被多线程同时写坏）。
        """
        return [c for c in self.columns(table) if not self._skip_value_column(c)]

    def _sample_table(self, table: str, cols: list[Column],
                      limit: int = VALUE_SAMPLE_LIMIT) -> dict[str, ValueProfile]:
        """一张表一条 SQL，把候选列各取一段样本，在本地数一遍。

        为什么能这么改：原实现是「每列一条 GROUP BY + LIMIT 21」，列一多就是 N+1；
        但判定枚举列只需要「不同取值 ≤ 20 且每个值 ≤ 32 字」，取几千行样本在本地数
        完全够用，对大表还比全表 GROUP BY 更省。

        判据：
        - 取值少且短 → enum，逐个列出（超过 limit 记 truncated）；
        - 取值多 → high_card，不列值，只留一句「这是名称列」的声明；
        - 有值超长 → long_text，声明成正文列，劝模型别拿它精确匹配。

        后两种以前是「整列丢掉」，丢掉的代价不是召回变差，而是模型无法判断
        「这个名称在库里到底存不存在」，只能编一个 0 交卷。
        """
        if not cols:
            return {}
        q = self.quote
        select = ", ".join(
            f"SUBSTR({q(c.name)}, 1, {VALUE_SAMPLE_CHARS}) AS c{i}"
            for i, c in enumerate(cols)
        )
        sql = f"SELECT {select} FROM {q(table)} LIMIT {VALUE_SAMPLE_ROWS}"
        try:
            # 抽样是纯读，超时给宽一点：大表首批 5000 行偶尔要先打开表
            _, rows = self.execute(sql, limit=VALUE_SAMPLE_ROWS, timeout=30.0)
        except Exception:
            return {}             # 单表采样失败不该拖垮整次索引构建

        out: dict[str, ValueProfile] = {}
        for i, col in enumerate(cols):
            key = f"c{i}"
            counter: dict[str, int] = {}
            too_long = False
            for row in rows:
                value = row.get(key)
                if value is None:
                    continue
                value = str(value)
                if not value:
                    continue
                if len(value) > MAX_VALUE_LEN:
                    too_long = True
                    break         # 正文/描述/全文列：不枚举取值
                counter[value] = counter.get(value, 0) + 1
            profile = ValueProfile(column=col.name, comment=col.comment or "")
            if too_long:
                # 只看到一两个长值就断定了：不去数它有多少种，免得多拉一遍数据
                profile.kind = "long_text"
                out[col.name] = profile
                continue
            if not counter:
                continue          # 全 NULL 或全空串：没有信息可给
            profile.distinct = len(counter)
            if profile.distinct > MAX_VALUE_CARDINALITY:
                kind = declaration_kind(col.name, col.comment or "")
                if kind == "skip":
                    continue      # 没有名称语义的高基数列：写进去也是噪音
                profile.kind = kind
                out[col.name] = profile
                continue
            vals = [v for v, _ in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))]
            profile.values = vals[:limit]
            profile.truncated = len(vals) > limit
            out[col.name] = profile
        return out

    def value_profile_many(
        self, tables: list[str], limit: int = VALUE_SAMPLE_LIMIT, workers: int = 8,
        columns: dict[str, list[Column]] | None = None,
    ) -> dict[str, dict[str, ValueProfile]]:
        """批量采样并保留完整画像（枚举值 + 名称列/长文本声明）。

        与 value_samples_many 共用同一次采样，区别只在返回的东西：
        那个给测试和历史调用方，只要枚举值；这个给建索引，声明也要。
        """
        tables = list(tables)
        out: dict[str, dict[str, ValueProfile]] = {t: {} for t in tables}
        plan: dict[str, list[Column]] = {}
        for t in tables:
            # 主线程读元数据：并发时才不会多个线程同时写同一个元数据缓存
            known = columns.get(t) if columns else None
            source_cols = known if known is not None else self.columns(t)
            cols = [c for c in source_cols if not self._skip_value_column(c)]
            if cols:
                plan[t] = cols
        if not plan:
            return out
        if len(plan) == 1 or workers <= 1:
            for t, cols in plan.items():
                out[t] = self._sample_table(t, cols, limit)
            return out
        with ThreadPoolExecutor(max_workers=min(workers, len(plan))) as pool:
            futures = {
                pool.submit(self._sample_table, t, cols, limit): t
                for t, cols in plan.items()
            }
            for fut in as_completed(futures):
                t = futures[fut]
                try:
                    out[t] = fut.result()
                except Exception:
                    out[t] = {}
        return out

    def value_samples_many(
        self, tables: list[str], limit: int = VALUE_SAMPLE_LIMIT, workers: int = 8,
        columns: dict[str, list[Column]] | None = None,
    ) -> dict[str, dict[str, list[str]]]:
        """批量采样的「只要枚举值」视图：每表一条 SQL + 多表并发。

        串行时 1000 张表就要等 1000 次往返；这里按表并发（默认 8 路，各线程用自己的
        连接），单表失败只影响它自己的值域文档，不影响整次索引构建。

        columns 可由调用方传入已读好的字段清单（建索引时本来就为每张表读过一遍），
        省掉再问一次元数据——SQLite 那条路每问一次表结构就是一次 `PRAGMA`。
        """
        profiles = self.value_profile_many(
            tables, limit=limit, workers=workers, columns=columns
        )
        return {
            t: {c: p.values for c, p in cols.items() if p.enumerated}
            for t, cols in profiles.items()
        }

    def value_samples(self, table: str, limit: int = VALUE_SAMPLE_LIMIT) -> dict[str, list[str]]:
        """单表采样：保留这个入口给测试与单表场景，内部走批量实现，逻辑只有一份。"""
        return self.value_samples_many([table], limit=limit, workers=1).get(table, {})

    def value_document(self, table: str, samples: dict) -> str:
        """把值域写成一条独立文档，让「问具体名称」的问题能直接召回这张表。

        文档里同时放两类东西：
        - 枚举列的具体取值（最强的召回信号，直接对着用户说的名称）；
        - 名称列 / 长文本列的声明（不列值，但告诉模型「这类列该怎么匹配」）。

        第二类以前被整列丢掉，丢的不只是召回，还有「存不存在」的判断依据：
        模型不知道商品名是名称列，就会把不存在的商品当 0 交卷。所以这里除了
        说怎么查，还要说「查不到就是没有」。
        """
        profiles = as_value_profiles(samples)
        if not profiles:
            return ""
        enum_lines: list[str] = []
        name_lines: list[str] = []
        id_lines: list[str] = []
        text_lines: list[str] = []
        for name, p in profiles.items():
            label = f"{name}（{p.comment}）" if p.comment else name
            if p.enumerated:
                line = f"- {label} 列取值包括：{'、'.join(p.values)}"
                if p.truncated:
                    line += f"（样本内共 {p.distinct} 种，此处列前 {len(p.values)} 个）"
                enum_lines.append(line)
            elif p.kind == "high_card":
                name_lines.append(
                    f"- {label} 是名称类字段，样本内 {p.distinct} 种取值，不逐个列出；"
                    f"查具体名称用 WHERE {name} LIKE '%名称%'。"
                )
            elif p.kind == "identifier":
                id_lines.append(
                    f"- {label} 是唯一编码字段（样本内 {p.distinct} 种取值），"
                    "按精确值等值匹配，不要用 LIKE 模糊匹配。"
                )
            else:
                text_lines.append(f"- {label} 是长文本字段，不做取值枚举，不要拿它做等值匹配。")

        # 声明类每类只留几条：值域文档是「问具体名称」的召回信号，
        # 塞满一堆编码列会让真正的名称列被稀释。
        parts = [f"数据表 {table} 的字段取值（问题里的具体名称通常来自这里）："]
        parts.extend(enum_lines)
        parts.extend(name_lines[:4])
        parts.extend(id_lines[:3])
        parts.extend(text_lines[:2])
        parts.append(
            "若问题里出现上面列出的名称，说明问的就是这张表，"
            "应使用 WHERE 列名 LIKE '%名称%' 过滤，不要判为越界。"
        )
        if name_lines:
            parts.append(
                "名称类字段 LIKE 匹配不到时，说明该名称在这张表里确实没有，"
                "应如实说明「没有这个名称」，不要用 0 或空结果充当答案。"
            )
        return "\n".join(parts)

    def schema_document(self, table: str, cols: list[Column],
                        related: list[Relation] | None = None,
                        values: dict[str, list[str]] | None = None) -> str:
        """把一张表翻成一段人话，供向量检索召回。

        字段名故意出现两次（细节版 + 纯名字版）以提升命中率，但第二遍不再重复
        类型与注释，否则文档会膨胀到上千字、挤占检索上下文。
        """
        detail = "、".join(c.describe() for c in cols)
        names = "、".join(c.name for c in cols)
        comment = self.table_comment(table)
        head = f"数据表 {table}"
        if comment:
            head += f"（{comment}）"
        text = (f"{head} 的结构：包含字段 {detail}。"
                f"表名 {table}，可用于 SELECT 查询，字段包括 {names}。")
        pk = [c.name for c in cols if c.pk]
        if pk:
            text += f" 主键：{'、'.join(pk)}。"
        if related:
            text += " 与其它表的关联：" + "；".join(
                self.brief_relation(r) for r in related[:6]
            ) + "。"
        profiles = as_value_profiles(values)
        enum = [(c, p) for c, p in profiles.items() if p.enumerated]
        names = [c for c, p in profiles.items() if p.kind == "high_card"]
        if enum:
            # 结构文档里带一份缩略值域：模型即使只召回结构，也能看到实体名
            preview = "；".join(
                f"{c} 有 {'、'.join(p.values[:5])}" for c, p in enum[:4]
            )
            text += f" 常见取值：{preview}。"
        if names:
            # 高基数列不列值，但必须让模型知道「这是名称列」，否则它会以为库里没这个名字
            text += f" 名称类字段（取值多未枚举，查名称用 LIKE）：{'、'.join(names[:6])}。"
        return text

    def relation_document(self, relations: list[Relation]) -> str:
        """跨表问题用的全局关系图。

        只保留「一对多」这一侧：多对一的表述对生成 SQL 没有额外信息量，而
        一对多正是 JOIN 后行数被放大的方向，也是金额重复计算的根源。
        全部 23 条关系塞进一条文档会让检索上下文被稀释，这里做收敛。
        """
        risky = [r for r in relations if r.one_to_many]
        if not risky:
            return ""
        lines = [f"数据表之间的一对多关联（共 {len(risky)} 条），JOIN 前必须确认聚合粒度："]
        for rel in risky:
            lines.append("- " + rel.describe())
        lines.append(
            "涉及一对多关联时，不要对「一」方表的字段做 SUM/AVG/COUNT，"
            "否则 JOIN 后同一行会被重复累加；需要跨表汇总时，先在子查询里按主键聚合再关联。"
        )
        return "\n".join(lines)

    def money_document(self, groups: dict[str, list[tuple[str, str]]]) -> str:
        """同名金额字段的口径提醒，单独成一条文档更容易被「金额」类问题召回。"""
        if not groups:
            return ""
        parts = ["多个表存在同名字段，含义与粒度可能不同，汇总时只能选一个，不能相加："]
        for name, hits in sorted(groups.items()):
            where = "、".join(f"{t}.{name}({typ})" for t, typ in hits)
            parts.append(f"- {where}")
        parts.append("同一概念在不同表里是不同粒度（如订单级与明细级），混用会导致金额被重复计算。")
        return "\n".join(parts)


class SQLiteSource(BaseSource):
    """文件导入后的本地库：物理只读、零额外依赖。"""

    kind = "sqlite"
    dialect = "sqlite"

    def __init__(self, db_path: str | Path, notes_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.notes_path = Path(notes_path) if notes_path else None

    @property
    def label(self) -> str:
        return f"SQLite · {self.db_path.name}"

    def fingerprint(self) -> str:
        return f"sqlite:{self.db_path.resolve().as_posix()}"

    def quote(self, ident: str) -> str:
        return '"' + str(ident).replace('"', '""') + '"'

    def tables(self) -> list[str]:
        conn = readonly_connection(self.db_path)
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            return [r[0] for r in rows]
        finally:
            conn.close()

    def columns(self, table: str) -> list[Column]:
        conn = readonly_connection(self.db_path)
        try:
            rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
            return [
                Column(name=r[1], type=(r[2] or "TEXT"), pk=bool(r[5]),
                       nullable=not bool(r[3]))
                for r in rows
            ]
        finally:
            conn.close()

    def declared_foreign_keys(self) -> dict[tuple[str, str], tuple[str, str]]:
        out: dict[tuple[str, str], tuple[str, str]] = {}
        conn = readonly_connection(self.db_path)
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()]
            for t in tables:
                for row in conn.execute(f'PRAGMA foreign_key_list("{t}")').fetchall():
                    out[(t, row[3])] = (row[2], row[4])
        finally:
            conn.close()
        return out

    def execute(self, sql: str, limit: int = 200, timeout: float = 5.0
                ) -> tuple[list[str], list[dict[str, Any]]]:
        conn = readonly_connection(self.db_path)
        try:
            conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
            cur = conn.execute(sql)
            cols = [c[0] for c in cur.description] if cur.description else []
            rows = cur.fetchmany(limit)
            return cols, self.normalize_rows(cols, rows)
        finally:
            conn.close()

    def syntax_check(self, sql: str) -> tuple[bool, str]:
        conn = readonly_connection(self.db_path)
        try:
            conn.execute("EXPLAIN QUERY PLAN " + sql)
            return True, "ok"
        except sqlite3.Error as exc:
            return False, f"SQL 语法错误：{exc}"
        finally:
            conn.close()


class _PooledConn:
    """复用连接的薄包装：上层照常调用 close()，实际不关闭。

    MySQL 每次建连要重新握手 + 认证（实测约 300ms）。一次索引构建要问几十次
    元数据，若每次都新建连接，切换数据集要等十几秒。这里用线程本地连接，
    上层代码一行不用改（close 变成空操作）。
    """

    __slots__ = ("_conn",)

    def __init__(self, conn) -> None:
        self._conn = conn

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self) -> None:  # noqa: D401 - 故意不关闭
        return None


class MySQLSource(BaseSource):
    """直连业务库：数据始终是最新的，不再需要导出文件、也不再受导入行数限制。

    只读保障说明：SQLite 那条路是文件级物理只读，MySQL 没有等价物，只能靠
    1) 只读账号（首选）2) 会话级 TRANSACTION READ ONLY 3) 上层 SQL 白名单校验。
    因此本实现会主动检测当前账号是否真的只读，并在结果里如实回报。
    """

    kind = "mysql"
    dialect = "mysql"

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 3306,
        user: str = "root",
        password: str = "",
        database: str = "",
        notes_path: str | Path | None = None,
        connect_timeout: int = 5,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self._password = password
        self.database = database
        self.notes_path = Path(notes_path) if notes_path else None
        self.connect_timeout = connect_timeout
        self._tables_cache: list[str] | None = None
        self._columns_cache: dict[str, list[Column]] = {}
        self._comments_cache: dict[str, str] | None = None

    @property
    def label(self) -> str:
        return f"MySQL · {self.user}@{self.host}:{self.port}/{self.database}"

    def fingerprint(self) -> str:
        return f"mysql:{self.user}@{self.host}:{self.port}/{self.database}"

    def quote(self, ident: str) -> str:
        return "`" + str(ident).replace("`", "``") + "`"

    # ------------------------------------------------------------ 连接
    def _connect(self):
        try:
            import pymysql
        except ImportError as exc:  # pragma: no cover - 依赖缺失时给明确指引
            raise RuntimeError(
                "缺少 MySQL 驱动，请执行：pip install pymysql"
            ) from exc

        # 线程本地连接：同一线程复用，不同线程互不干扰（FastAPI 线程池友好）
        local = self.__dict__.setdefault("_thread_local", threading.local())
        conn = getattr(local, "conn", None)
        if conn is not None:
            try:
                conn.ping(reconnect=True)
                return _PooledConn(conn)
            except Exception:
                local.conn = None

        conn = pymysql.connect(
            host=self.host,
            port=self.port,
            user=self.user,
            password=self._password,
            database=self.database or None,
            charset="utf8mb4",
            connect_timeout=self.connect_timeout,
            read_timeout=60,
            write_timeout=60,
            autocommit=True,
        )
        local.conn = conn
        # 新连接没有任何会话级设置，守卫状态必须一起清零，否则会误以为已经设过
        local.guard = None
        return _PooledConn(conn)

    def close(self) -> None:
        """释放当前线程的复用连接（进程退出或切换数据集时调用）。"""
        local = self.__dict__.get("_thread_local")
        conn = getattr(local, "conn", None) if local else None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            local.conn = None

    def _session_guard(self, cur, timeout: float) -> None:
        """会话级只读 + 执行超时；低版本 MySQL 不支持时静默跳过。

        这两个 SET 是会话级的，同一条连接上设一次就一直有效。原实现每条 SQL 前都发
        一次，等于把每次查询的往返数翻了三倍（值域采样时尤其明显）；这里按连接记住
        已经设过的状态，超时值变了才重设。
        """
        local = self.__dict__.setdefault("_thread_local", threading.local())
        state = getattr(local, "guard", None)
        if state is None:
            state = local.guard = {"readonly": False, "ms": None}
        if not state["readonly"]:
            try:
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                state["readonly"] = True
            except Exception:
                pass
        ms = int(timeout * 1000)
        if state["ms"] != ms:
            try:
                cur.execute("SET SESSION MAX_EXECUTION_TIME = %d" % ms)
                state["ms"] = ms
            except Exception:
                pass

    def ping(self) -> dict:
        """连接自检：返回版本、库、账号、是否只读账号，供前端连接测试使用。"""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION(), DATABASE(), CURRENT_USER()")
                version, db, current_user = cur.fetchone()
                readonly = None
                try:
                    cur.execute("SHOW GRANTS FOR CURRENT_USER()")
                    grants = " ".join(str(r[0]) for r in cur.fetchall()).upper()
                    readonly = not any(
                        k in grants for k in
                        ("ALL PRIVILEGES", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER")
                    )
                except Exception:
                    readonly = None
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'",
                    (db or self.database,),
                )
                table_count = int(cur.fetchone()[0])
            return {
                "ok": True,
                "server_version": version,
                "database": db,
                "current_user": current_user,
                "table_count": table_count,
                "readonly_account": readonly,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------ 元数据
    def tables(self) -> list[str]:
        if self._tables_cache is not None:
            return list(self._tables_cache)
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                # 只取基表：视图定义往往很重，对其做全表聚合探测会拖垮连接时间；
                # 需要查视图时由用户显式在 SQL 里写，仍然受白名单与只读校验管辖。
                cur.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' "
                    "ORDER BY TABLE_NAME",
                    (self.database,),
                )
                names = [r[0] for r in cur.fetchall()]
            self._tables_cache = names
            return list(names)
        finally:
            conn.close()

    def _load_meta(self) -> None:
        """一次性把所有表的字段与注释读进缓存。

        information_schema 每次查询都要打开表定义，逐表问 16 张表实测要 3 秒以上。
        合并成两条 SQL 之后整个索引构建从 4.4s 降到 1s 出头。
        """
        if self._comments_cache is not None:
            return
        conn = self._connect()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, "
                "COLUMN_KEY, COLUMN_COMMENT FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = %s ORDER BY TABLE_NAME, ORDINAL_POSITION",
                (self.database,),
            )
            for tname, cname, ctype, nullable, ckey, ccomment in cur.fetchall():
                self._columns_cache.setdefault(tname, []).append(
                    Column(
                        name=cname, type=ctype, comment=(ccomment or "").strip(),
                        pk=(ckey == "PRI"), nullable=(nullable == "YES"),
                    )
                )
            cur.execute(
                "SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'",
                (self.database,),
            )
            self._comments_cache = {
                r[0]: (r[1] or "").strip() for r in cur.fetchall()
            }

    def columns(self, table: str) -> list[Column]:
        self._load_meta()
        return list(self._columns_cache.get(table, []))

    def table_comment(self, table: str) -> str:
        self._load_meta()
        return (self._comments_cache or {}).get(table, "")

    def declared_foreign_keys(self) -> dict[tuple[str, str], tuple[str, str]]:
        out: dict[tuple[str, str], tuple[str, str]] = {}
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME, "
                    "REFERENCED_COLUMN_NAME FROM information_schema.KEY_COLUMN_USAGE "
                    "WHERE TABLE_SCHEMA = %s AND REFERENCED_TABLE_NAME IS NOT NULL",
                    (self.database,),
                )
                for child, child_col, parent, parent_col in cur.fetchall():
                    out[(child, child_col)] = (parent, parent_col)
        finally:
            conn.close()
        return out

    # ------------------------------------------------------------ 执行
    def execute(self, sql: str, limit: int = 200, timeout: float = 5.0
                ) -> tuple[list[str], list[dict[str, Any]]]:
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                self._session_guard(cur, timeout)
                cur.execute(sql)
                cols = [d[0] for d in (cur.description or [])]
                rows = cur.fetchmany(limit)
            return cols, self.normalize_rows(cols, rows)
        finally:
            conn.close()

    def syntax_check(self, sql: str) -> tuple[bool, str]:
        """用 EXPLAIN 做预检：只出执行计划，不真正取数。"""
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute("EXPLAIN " + sql)
                cur.fetchall()
            return True, "ok"
        except Exception as exc:
            return False, f"SQL 语法错误：{exc}"
        finally:
            conn.close()


def build_source(spec: dict) -> BaseSource:
    """按数据集登记信息装配数据源。spec 来自 manifest.json。"""
    kind = str(spec.get("type") or "sqlite").lower()
    if kind == "mysql":
        return MySQLSource(
            host=spec.get("host", "127.0.0.1"),
            port=int(spec.get("port", 3306)),
            user=spec.get("user", "root"),
            password=spec.get("password", ""),
            database=spec.get("database", ""),
            notes_path=spec.get("notes_path"),
            connect_timeout=int(spec.get("connect_timeout", 5)),
        )
    return SQLiteSource(spec["db_path"], spec.get("notes_path"))
