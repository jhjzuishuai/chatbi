# -*- coding: utf-8 -*-
"""Agent 工具集：LangChain StructuredTool，供 ReAct Agent 自主调用。

关键点（面试常问）：护栏不放在 prompt 里靠模型自觉，而是内建在工具实现里。
run_readonly_sql 复用与主工作流完全相同的 validate_sql / syntax_check /
mode=ro 执行，所以「Agent 自主选工具」不会绕过安全边界。

工具刻意做成**异质**的，否则考不出「选择」能力：
- 数据类：list_tables / describe_table / search_schema（表结构）
- 文档类：search_docs（业务规则，表结构里查不到的东西）
- 外部类：lookup_reference（系统外的参考数据，有独立的失败模式）
- 变更类：save_as_dataset（只登记提案，不执行；真正写入在人工确认之后）

描述里都写清「什么时候该用我 / 什么时候不该用我」——模型选错工具，八成不是
它笨，而是描述里只说了「我能干什么」，没说「你什么时候该找我」。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from .embeddings import tokenize
from .hitl import validate_write
from .sql_guard import execute_readonly, syntax_check, validate_sql

# 演示用的「外部参考数据」：模拟调第三方接口。真实项目里换成 HTTP 调用即可，
# 关键是保留同一套契约：有来源、有失败态、不编造。
_REFERENCE: dict[str, dict[str, str]] = {
    "汇率": {
        "USD/CNY": "7.10（演示数据，非实时）",
        "EUR/CNY": "7.75（演示数据，非实时）",
        "更新频率": "真实场景应每日同步；本项目内置固定值，避免演示时联网失败",
    },
    "单位换算": {
        "1 万元": "10000 元",
        "1 千元": "1000 元",
        "1 箱": "按商品而定，见商品表规格字段",
    },
    "节假日": {
        "2026 春节": "2 月 17 日 - 2 月 23 日",
        "2026 国庆": "10 月 1 日 - 10 月 7 日",
    },
    "税率": {
        "增值税一般税率": "13%（货物）",
        "说明": "仅作参考，实际以财务口径为准",
    },
}


def _split_sections(text: str) -> list[dict]:
    """把知识库按 `## 标题` 切成小节；没有标题就当一整节。"""
    sections: list[dict] = []
    title, buf = "概述", []
    for line in text.splitlines():
        if line.startswith("## "):
            if buf:
                sections.append({"title": title, "text": "\n".join(buf).strip()})
            title, buf = line[3:].strip(), [line]
        else:
            buf.append(line)
    if buf:
        sections.append({"title": title, "text": "\n".join(buf).strip()})
    return [s for s in sections if s["text"]]


def build_tools(runtime) -> list[StructuredTool]:
    """每个工具都返回字符串（JSON），便于 ToolMessage 序列化与前端展示。"""

    def list_tables() -> str:
        return json.dumps(
            {"tables": sorted(runtime.allowed_tables), "namespace": runtime.namespace},
            ensure_ascii=False,
        )

    def describe_table(table: str) -> str:
        name = str(table or "").strip()
        if name.lower() not in runtime.allowed_tables:
            return json.dumps({"error": f"表 {name!r} 不在白名单内"}, ensure_ascii=False)
        # 走数据源抽象：本地 SQLite 与 MySQL 直连都能取到字段，不再写死 PRAGMA
        cols = runtime.source.columns(name)
        count = runtime.source.row_count(name)
        return json.dumps(
            {"table": name, "rows": count,
             "fields": [
                 {"name": c.name, "type": c.type, "comment": c.comment}
                 for c in cols
             ]},
            ensure_ascii=False,
        )

    def search_schema(query: str) -> str:
        # 不传 k：表级下 k 是「选几张表」，写死 top_k=4 会让 ReAct 这条路
        # 只选 4 张表，和工作流的 15 张对不上（同一类接线 bug 曾出现在图里）。
        docs = runtime.schema.retrieve(str(query or ""))
        return json.dumps(
            {"documents": [{"kind": d["kind"], "tables": d["tables"],
                            "text": d["text"][:400]} for d in docs]},
            ensure_ascii=False,
        )

    def run_readonly_sql(sql: str) -> str:
        ok, reason, normalized = validate_sql(
            sql, runtime.allowed_tables, runtime.settings.row_limit
        )
        if ok:
            ok, reason = syntax_check(normalized, source=runtime.source)
        if not ok:
            return json.dumps(
                {"status": "blocked", "reason": reason, "columns": [], "rows": []},
                ensure_ascii=False,
            )
        try:
            cols, rows = execute_readonly(
                normalized, runtime.db_path,
                row_limit=runtime.settings.row_limit,
                timeout=runtime.settings.query_timeout,
                source=runtime.source,
            )
        except Exception as exc:  # 工具失败不能让整张图崩掉
            return json.dumps(
                {"status": "error", "reason": f"{type(exc).__name__}: {exc}",
                 "columns": [], "rows": []},
                ensure_ascii=False,
            )
        return json.dumps(
            {"status": "ok", "sql": normalized, "columns": cols, "rows": rows[:20]},
            ensure_ascii=False, default=str,
        )

    def search_docs(query: str) -> str:
        """业务规则文档检索：与表结构无关的「怎么算」问题走这里。"""
        path = Path(getattr(runtime.settings, "knowledge_path", "") or "")
        if not path.exists():
            return json.dumps(
                {"status": "no_knowledge", "documents": [],
                 "reason": f"业务知识库不存在：{path}"},
                ensure_ascii=False,
            )
        try:
            sections = _split_sections(path.read_text(encoding="utf-8"))
        except OSError as exc:
            return json.dumps(
                {"status": "error", "documents": [], "reason": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            )
        q_tokens = set(tokenize(str(query or "")))
        # 关键词覆盖度打分：命中不同词的数量 / 问题词数，简单但可解释
        scored = []
        for section in sections:
            tokens = set(tokenize(section["text"] + " " + section["title"]))
            hit = len(q_tokens & tokens)
            if hit:
                scored.append((hit / (len(q_tokens) or 1), hit, section))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return json.dumps(
            {
                "status": "ok" if scored else "no_match",
                "documents": [
                    {"title": s["title"], "text": s["text"][:600], "score": round(score, 3)}
                    for score, _, s in scored[:3]
                ],
                "source": str(path.name),
            },
            ensure_ascii=False,
        )

    def lookup_reference(topic: str) -> str:
        """查系统外的参考数据；命中不到就明说，不要猜。"""
        key = str(topic or "").strip()
        if not key:
            return json.dumps(
                {"status": "not_found", "available": sorted(_REFERENCE)},
                ensure_ascii=False,
            )
        for name, entries in _REFERENCE.items():
            if name in key or key in name:
                return json.dumps(
                    {"status": "ok", "topic": name, "entries": entries,
                     "source": "builtin-reference", "stale": True},
                    ensure_ascii=False,
                )
        return json.dumps(
            {"status": "not_found", "topic": key, "available": sorted(_REFERENCE),
             "hint": "没有该主题的参考数据，不要自行编造数值"},
            ensure_ascii=False,
        )

    def save_as_dataset(name: str, sql: str, reason: str = "") -> str:
        """变更类工具：只登记提案，绝不落盘。真正执行在人工确认之后。"""
        ok, why, normalized = validate_write({"name": name, "sql": sql}, runtime)
        if not ok:
            return json.dumps(
                {"status": "blocked", "reason": why}, ensure_ascii=False
            )
        return json.dumps(
            {
                "status": "awaiting_confirmation",
                "proposal": {"tool": "save_as_dataset", "name": name,
                             "sql": normalized, "reason": reason},
                "note": "已登记，等待用户确认；确认前不会写入任何文件。"
                        "不要重复调用本工具，也不要用 run_readonly_sql 代替执行。",
            },
            ensure_ascii=False,
        )

    dialect = getattr(getattr(runtime, "source", None), "dialect", "sqlite")
    specs: list[tuple[str, Any, str]] = [
        ("list_tables", list_tables,
         "列出当前数据集中所有可查询的表名。开始分析前先调用它；"
         "如果已经知道要查哪张表，可以跳过。"),
        ("describe_table", describe_table,
         "查看某张表的字段名、类型、注释与行数。参数 table 为表名。"
         "写 SQL 前不确定字段名时用它；只问数量、不涉及字段时不必调用。"),
        ("search_schema", search_schema,
         "按自然语言检索表结构、字段常见取值与指标口径，用于确认字段含义"
         "（如 GMV 怎么算）或定位某个具体名称存在哪个字段。"
         "问题里出现具体物料/商品/客户名称时优先用它；"
         "如果字段名已经确定、只是要算个数，不必调用，直接写 SQL 更省一轮。"),
        ("search_docs", search_docs,
         "检索业务规则文档（退款是否计入销售额、对账差异怎么解释等）。"
         "当问题问的是「规则 / 口径差别 / 为什么」而不是「有哪些字段」时用它；"
         "表结构里查不到这类答案，不要用 search_schema 硬凑。"),
        ("lookup_reference", lookup_reference,
         "查询系统外的参考数据：汇率、单位换算、节假日、税率。"
         "当问题涉及本单位之外的换算或外部标准时用它；"
         "查不到会返回 not_found，此时应如实说明，不要编数字。"),
        ("run_readonly_sql", run_readonly_sql,
         f"执行一条只读 SELECT（{dialect} 方言）并返回结果。参数 sql 为 SQL 语句；"
         "工具内部会做白名单、黑名单、语法预检与行数限制校验。"
         "字段名确定后用它取数；一次只写一条 SELECT，不要拼接多条语句，"
         "报错时按返回的原因改 SQL 再试。"),
        ("save_as_dataset", save_as_dataset,
         "把一条查询结果保存为新数据集（变更操作，需用户确认后才执行）。"
         "只有当用户明确要求「保存 / 存下来 / 导出成数据集」时才调用；"
         "普通查询不要用。调用后立即停止，等确认结果，不要重复调用。"),
    ]
    return [
        StructuredTool.from_function(func=fn, name=name, description=desc)
        for name, fn, desc in specs
    ]
