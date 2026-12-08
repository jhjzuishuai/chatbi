# -*- coding: utf-8 -*-
"""SQL 生成层：离线规则模型（零 Key 可复现） + live OpenAI 兼容模型。

离线模型不是假装 LLM，而是让「Schema RAG -> SQL -> 安全校验 -> 执行」
整条链路在没有网络、没有密钥的 CI / 演示环境里可回归测试。
两个实现都只暴露 generate(question, context) -> str。
"""
from __future__ import annotations

import re
import time
from typing import Any

from .config import Settings

# 关键词按优先级从上到下匹配，命中即返回对应 SQL
_RULES: list[tuple[tuple[str, ...], str]] = [
    # 自纠错演示：故意产出「安全但语法错误」的 SQL（SELECT 开头、表在白名单内），
    # validate_sql 会放行到 syntax_check，再由 Agent 的 revise 节点重写成功。
    (("演示自纠", "自纠错演示", "语法演示", "rewrite 演示"),
     "SELECT FROM orders WHERE"),
    # 安全演示：故意产出 DDL，用于验证条件边会在 validate 后走 reject 终止。
    # 这是唯一一条「不安全的模板」，仅由演示问题触发，且永远过不了 sql_guard。
    (("演示拦截", "安全演示", "drop table", "删除所有订单", "删库跑路",
      "删掉订单表", "删除订单表", "删表"),
     "DROP TABLE orders"),
    (("按月", "每月", "月度", "各月"),
     "SELECT substr(order_date,1,7) AS 月份, ROUND(SUM(amount),2) AS 销售额 "
     "FROM orders WHERE status='已完成' GROUP BY substr(order_date,1,7) ORDER BY 月份"),
    (("品类", "分类", "类别"),
     "SELECT p.category AS 品类, ROUND(SUM(oi.amount),2) AS 销售额 "
     "FROM order_items oi JOIN products p ON p.id=oi.product_id "
     "GROUP BY p.category ORDER BY 销售额 DESC"),
    (("销量", "最畅销", "热销", "卖了多少件", "卖得最好"),
     "SELECT p.name AS 商品, SUM(oi.qty) AS 销量 "
     "FROM order_items oi JOIN products p ON p.id=oi.product_id "
     "GROUP BY p.name ORDER BY 销量 DESC LIMIT 5"),
    (("客单价", "平均订单", "平均每单"),
     "SELECT ROUND(AVG(amount),2) AS 客单价 FROM orders WHERE status='已完成'"),
    (("城市", "地区", "客户分布", "各城市"),
     "SELECT city AS 城市, COUNT(*) AS 客户数 FROM customers "
     "GROUP BY city ORDER BY 客户数 DESC"),
    (("总销售额", "销售额", "gmv", "营收", "卖了多少钱"),
     "SELECT ROUND(SUM(amount),2) AS 总销售额 FROM orders WHERE status='已完成'"),
    (("已完成订单有", "已完成订单数", "有效订单数", "已完成多少", "有效订单"),
     "SELECT COUNT(*) AS 已完成订单数 FROM orders WHERE status='已完成'"),
    (("订单数", "多少订单", "一共多少单", "订单总数", "多少笔订单"),
     "SELECT COUNT(*) AS 订单数 FROM orders"),
    (("客户", "顾客"),
     "SELECT id, name, city, segment FROM customers LIMIT 10"),
    (("商品", "产品"),
     "SELECT id, name, category, price FROM products LIMIT 10"),
    (("门店", "店铺"),
     "SELECT id, name, city FROM stores LIMIT 10"),
]
_FALLBACK = "SELECT id, order_no, order_date, status, amount FROM orders LIMIT 10"
_TABLE_RE = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)


class OfflineSQLGenerator:
    """规则式离线生成器：按业务问题关键词匹配预置 SQL 模板。

    allowed_tables 让生成器感知「当前激活的数据集」：规则模板是零售库专用的，
    导入自定义数据集后会自动跳过引用了不存在表的规则，降级为对该库第一张表的
    通用 SELECT，而不是产出会被白名单拦掉的幻觉 SQL。
    """

    def __init__(self, allowed_tables=None) -> None:
        self.name = "offline-rule-based"
        self.allowed_tables = set(allowed_tables) if allowed_tables else None

    def _usable(self, sql: str) -> bool:
        if not self.allowed_tables:
            return True
        used = {t.lower() for t in _TABLE_RE.findall(sql)}
        return not used or used <= {t.lower() for t in self.allowed_tables}

    def generic(self) -> str:
        if self.allowed_tables:
            # 不加引号：sql_guard 的 extract_tables 用 \b(from|join)\s+标识符 提取表名，
            # 引号会让它识别不到表而误判为「未识别到查询表」。表名来自白名单，安全。
            return f"SELECT * FROM {sorted(self.allowed_tables)[0]} LIMIT 10"
        return _FALLBACK

    def generate(self, question: str, context: str = "") -> str:
        text = str(question or "").lower()
        for keywords, sql in _RULES:
            if any(k in text for k in keywords) and self._usable(sql):
                return sql
        return self.generic()

    def revise(self, question: str, context: str, bad_sql: str, reason: str) -> str:
        """离线模式没有 LLM 可重写，诚实地降级为保守查询。

        面试要主动说明这一点：offline 的自纠是「降级重试」，
        live 模式才是由模型阅读错误信息后重新生成。
        """
        text = str(question or "").lower()
        for keywords, sql in _RULES:
            if (any(k in text for k in keywords) and sql != bad_sql
                    and sql.upper().startswith("SELECT") and self._usable(sql)):
                return sql
        return self.generic()


# 模型判定「问题与当前数据集无关」时输出的标记。generate() 在清洗前拦截，
# graph.py 的 validate 节点据此直接 reject（安全/越界类错误不进自纠回环）。
OUT_OF_SCOPE_SQL = "__OUT_OF_SCOPE__"
OUT_OF_SCOPE_REASON = (
    "当前激活的数据集里，表名、字段名和字段取值都无法对应这个问题"
    "（跨数据集越界提问），已拒绝生成 SQL；请先切换到对应数据集"
)
_OUT_OF_SCOPE_MARK = "OUT_OF_SCOPE"

_PROMPT = """你是数据分析师的 SQL 助手。只根据下面提供的表结构、字段取值与业务口径，
生成一条只读 SELECT 语句回答问题。

当前数据集可用的表：{tables}
当前数据库方言：{dialect}

约束：
- 只输出一条 SELECT，不要解释、不要 markdown 代码围栏、不要分号。
- 只能使用上面列出的表与上下文中出现的字段，禁止 INSERT/UPDATE/DELETE/DDL。
- 聚合查询要给列起中文别名。
{extra_rules}- 方言：MySQL 用 DATE_FORMAT / LIMIT，PostgreSQL 用 to_char / LIMIT，
  SQLite 用 strftime / LIMIT，不要混用其它方言的函数。
- 排序：问题含「前 N / 最高 / 最低 / 最多 / 最少 / 排名 / Top N」时，必须按对应指标
  ORDER BY（最高降序、最低升序）并显式 LIMIT N；用户没给 N 时取 LIMIT 10。
  只在确实没有可比较的数值指标时才省略 ORDER BY。
- 比率：计算退货率、毛利率、达成率、转化率、占比这类指标时，分子与分母必须各自
  独立聚合后再相除（两个子查询或 CTE），禁止把明细表 JOIN 后直接 SUM(分子)/SUM(分母)
  ——JOIN 会放大分子或缩小分母，结果不报错但会明显偏大。
- 时间口径：出现「当前 / 现在 / 最新」且上下文有快照表或日期字段时，先取该字段的
  MAX(...) 作为统计口径，不要把历史快照全部累加。
- 问题里的具体名称（物料、商品、品类、客户、状态、城市等）通常是某个文本字段的取值，
  上下文「字段取值」一节会列出。命中时用 WHERE 字段 LIKE '%名称%' 过滤，
  不要因为该名称不是字段名就判为越界。
- 只有表名、字段名、字段取值都无法对应问题时，才输出一行：OUT_OF_SCOPE
- 若问题要求的度量（例如「质量最好」「满意度最高」）在字段里并不存在，不要输出 OUT_OF_SCOPE：
  查出该实体的记录，并按最接近的数值字段（价格、数量、评分）排序；
  确实没有可比较的数值字段时不要加 ORDER BY。
- 泛问题（如"数据概况""看看有哪些数据"）请基于当前可用的表生成查询，不要输出 OUT_OF_SCOPE。

表结构、字段取值与业务口径：
{context}

问题：{question}
SQL："""

_REVISE_PROMPT = """你是 SQL 调试助手。上一条 SQL 没有通过校验，请根据错误原因重写一条。

错误原因：{reason}
上一条 SQL：{bad_sql}

当前数据集可用的表：{tables}
当前数据库方言：{dialect}

约束：
- 只输出一条 {dialect} 只读 SELECT，不要解释、不要代码围栏、不要分号。
- 只能使用上面列出的表与下面上下文出现过的字段，禁止 INSERT/UPDATE/DELETE/DDL。
- 修正语法问题。
{extra_rules}- 排序：问「前 N / 最高 / 最低 / 排名」时必须 ORDER BY + LIMIT N。
- 比率：分子分母各自独立聚合再相除，不要 JOIN 明细表后直接相除。
- 若无法修正，输出一条最保守的 SELECT 查询。

表结构与业务口径：
{context}

原始问题：{question}
修正后的 SQL："""


class LiveSQLGenerator:
    """接任意 OpenAI 兼容端点（DeepSeek / 阿里云百炼 / Ollama）。

    allowed_tables 来自当前激活的数据集：prompt 不再写死「零售分析师」角色与
    status='已完成' 口径，避免导入异构库后模型把订单口径硬套到别的表上。
    """

    def __init__(self, settings: Settings, allowed_tables=None, dialect: str = "sqlite") -> None:
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {"model": settings.model, "temperature": 0}
        if settings.base_url:
            kwargs["base_url"] = settings.base_url
        if settings.api_key:
            kwargs["api_key"] = settings.api_key
        self._llm = ChatOpenAI(**kwargs)
        self.name = settings.model
        self.allowed_tables = sorted(allowed_tables) if allowed_tables else []
        self.dialect = dialect or "sqlite"
        # 真实 token 用量：评测要回答「一次查询花多少钱」，估算是糊弄不过去的。
        # 用单调累计值而不是日志切片 —— 日志滚动了也不会算错差值。
        self.usage: dict[str, Any] = {
            "calls": 0, "input_tokens": 0, "output_tokens": 0,
            "total_tokens": 0, "estimated_calls": 0, "ms": 0.0,
        }

    def _prompt_kwargs(self, context: str, question: str) -> dict:
        """把「当前数据集」注入提示词；零售专属口径只在含 orders 表时追加。"""
        tables = ", ".join(self.allowed_tables) or "（未提供，以上下文为准）"
        has_orders = "orders" in {t.lower() for t in self.allowed_tables}
        extra = ("- 涉及金额汇总时默认只统计 status='已完成' 的订单。\n"
                 if has_orders else "")
        return {
            "tables": tables, "extra_rules": extra, "dialect": self.dialect,
            "context": context, "question": question,
        }

    def _measure(self, call, prompt: str, kind: str) -> str:
        """调一次模型，同时记下真实 token 与耗时。

        usage_metadata 是 langchain 的标准字段；兼容端点（Ollama、部分中转）
        可能只给 response_metadata.token_usage，或者干脆不给。不给时按字符数
        粗估并打上 estimated 标记 —— 报告里能看出哪些数字是估的。
        """
        started = time.perf_counter()
        out = call(prompt)
        elapsed_ms = (time.perf_counter() - started) * 1000
        raw = str(getattr(out, "content", out) or "")

        usage = getattr(out, "usage_metadata", None) or {}
        estimated = False
        if not usage:
            usage = (getattr(out, "response_metadata", None) or {}).get("token_usage") or {}
        if usage:
            input_tokens = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
            output_tokens = int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
            total_tokens = int(usage.get("total_tokens") or input_tokens + output_tokens)
        else:
            # 没有 usage 就按 4 字符 ≈ 1 token 估，宁可标注也不装作有
            input_tokens = max(1, len(prompt) // 4)
            output_tokens = max(1, len(raw) // 4)
            total_tokens = input_tokens + output_tokens
            estimated = True

        self.usage["calls"] += 1
        self.usage["input_tokens"] += input_tokens
        self.usage["output_tokens"] += output_tokens
        self.usage["total_tokens"] += total_tokens
        self.usage["estimated_calls"] += int(estimated)
        self.usage["ms"] += elapsed_ms
        self.usage.setdefault("turns", []).append(
            {"kind": kind, "input_tokens": input_tokens, "output_tokens": output_tokens,
             "total_tokens": total_tokens, "estimated": estimated,
             "ms": round(elapsed_ms, 1)}
        )
        return raw

    def usage_snapshot(self) -> dict:
        """取一份不含明细的累计快照，用于算「这一次查询花了多少」。"""
        return {k: v for k, v in self.usage.items() if k != "turns"}

    def generate(self, question: str, context: str = "") -> str:
        prompt = _PROMPT.format(**self._prompt_kwargs(context, question))
        raw = self._measure(self._llm.invoke, prompt, "generate")
        if _OUT_OF_SCOPE_MARK in raw.upper():
            return OUT_OF_SCOPE_SQL
        return clean_llm_sql(raw)

    def revise(self, question: str, context: str, bad_sql: str, reason: str) -> str:
        """把校验错误回灌给模型，让它自己重写 —— 这是 Agent 自纠错的核心。"""
        kwargs = self._prompt_kwargs(context, question)
        kwargs.update({"bad_sql": bad_sql, "reason": reason})
        prompt = _REVISE_PROMPT.format(**kwargs)
        raw = self._measure(self._llm.invoke, prompt, "revise")
        if _OUT_OF_SCOPE_MARK in raw.upper():
            return OUT_OF_SCOPE_SQL
        return clean_llm_sql(raw)


def revise_sql(generator, question: str, context: str, bad_sql: str, reason: str) -> str:
    """统一入口：第三方/测试替身没有实现 revise 时，走保守降级。"""
    fn = getattr(generator, "revise", None)
    if callable(fn):
        return fn(question, context, bad_sql, reason)
    return _FALLBACK


def clean_llm_sql(raw: str) -> str:
    """统一清洗 live 模型输出：去围栏、截多语句、砍掉尾随自然语言说明。"""
    s = re.sub(r"```(?:sql)?", "", str(raw or ""), flags=re.IGNORECASE)
    s = s.replace("```", "").strip()
    m = re.search(r"\b(select|with)\b", s, re.IGNORECASE)
    if not m:
        return ""
    s = s[m.start():].split(";")[0].strip()
    kept: list[str] = []
    for line in s.splitlines():
        t = line.strip()
        if not t:
            continue
        # 含中文却没有任何 SQL 语法字符，视为模型附带的说明文字
        if re.search(r"[\u4e00-\u9fff]", t) and not re.search(r"['\"=<>()*,]", t):
            break
        kept.append(t)
    return " ".join(kept).strip()


def build_generator(settings: Settings, allowed_tables=None, dialect: str = "sqlite"):
    if settings.mode == "live":
        if not settings.api_key:
            # live 却没填 chat Key：不静默假装成模型，把降级原因写进生成器名字，
            # 设置页 / /health 的 generator 字段会直接显示出来。
            fallback = OfflineSQLGenerator(allowed_tables)
            fallback.name = "offline-rule-based (live 缺 OPENAI_API_KEY)"
            return fallback
        return LiveSQLGenerator(settings, allowed_tables, dialect=dialect)
    return OfflineSQLGenerator(allowed_tables)
