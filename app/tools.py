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
import time
from pathlib import Path
from typing import Any

from langchain_core.tools import StructuredTool

from .embeddings import tokenize
from .hitl import validate_write
from .sql_guard import execute_readonly, syntax_check, validate_sql

# 演示用的「外部参考数据」：内置默认值，文件缺失或写坏时用它兜底。
# 正式数据放 data/reference.json（带来源与更新日期），改它不用动代码。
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

# 按 (路径, mtime, size) 缓存：每轮问答都要读一次文件，读盘不能成为热点
_REF_CACHE: dict[str, tuple[float, int, dict]] = {}


def load_reference(settings) -> tuple[dict, dict]:
    """返回 (主题字典, 元信息)。文件不存在或格式不对 → 回退内置常量，不抛异常。"""
    fallback = {"source": "builtin-reference", "stale": True, "updated_at": ""}
    path = Path(getattr(settings, "reference_path", "") or "")
    if not str(path or ""):
        return _REFERENCE, fallback
    try:
        stat = path.stat()
    except OSError:
        return _REFERENCE, fallback
    key = str(path)
    hit = _REF_CACHE.get(key)
    if hit and hit[0] == stat.st_mtime and hit[1] == stat.st_size:
        payload = hit[2]
    else:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return _REFERENCE, {**fallback, "source": f"{path.name} 解析失败，已回退内置值"}
        if not isinstance(payload, dict) or not isinstance(payload.get("topics"), dict):
            return _REFERENCE, {**fallback, "source": f"{path.name} 缺少 topics 字段，已回退内置值"}
        _REF_CACHE[key] = (stat.st_mtime, stat.st_size, payload)
    meta = {
        "source": str(payload.get("source") or path.name),
        "stale": bool(payload.get("stale", False)),
        "updated_at": str(payload.get("updated_at") or ""),
    }
    return payload["topics"], meta


# 上限都定得很宽松，只拦「误操作」不拦正常使用：
# 一个主题 200 条、50 个主题、总共 10 万字，正常业务参考表远小于这个量级。
_MAX_REFERENCE_TOPICS = 50
_MAX_REFERENCE_ENTRIES = 200
_MAX_REFERENCE_CHARS = 100_000


def normalize_reference(topics: Any) -> dict[str, dict[str, str]]:
    """把前端传来的主题表收成可落盘的形状；不合法就地抛 ValueError。

    为什么在服务端再校验一遍：前端是手写 DOM，约束只在浏览器里生效；
    直接 curl 打接口可以绕过它。写坏的文件会让查参考的工具整体降级成内置值，
    表面上还能用，实际数字全错 —— 这种「静默错」比直接报错难查得多。
    """
    if not isinstance(topics, dict):
        raise ValueError("topics 必须是对象：{主题: {条目: 值}}")

    cleaned: dict[str, dict[str, str]] = {}
    total_chars = 0
    for raw_title, entries in topics.items():
        title = str(raw_title or "").strip()
        if not title:
            raise ValueError("主题名不能为空")
        if len(title) > 40:
            raise ValueError(f"主题名过长（上限 40 字）：{title[:20]}…")
        if not isinstance(entries, dict):
            raise ValueError(f"主题「{title}」必须是一组键值")
        if len(entries) > _MAX_REFERENCE_ENTRIES:
            raise ValueError(f"主题「{title}」条目过多（上限 {_MAX_REFERENCE_ENTRIES} 条）")

        rows: dict[str, str] = {}
        for raw_key, raw_value in entries.items():
            key = str(raw_key or "").strip()
            if not key:
                raise ValueError(f"主题「{title}」里有空的条目名")
            if isinstance(raw_value, bool) or raw_value is None:
                value = str(raw_value)
            elif isinstance(raw_value, (int, float)):
                value = str(raw_value)
            elif isinstance(raw_value, str):
                value = raw_value.strip()
            else:
                raise ValueError(f"「{title}.{key}」的值必须是文字")
            if len(value) > 500:
                raise ValueError(f"「{title}.{key}」的值过长（上限 500 字）")
            rows[key] = value
            total_chars += len(key) + len(value)
        # 空主题直接丢掉：前端「新增主题」后没填内容就保存，不该在文件里留空壳
        if rows:
            cleaned[title] = rows

    if not cleaned:
        raise ValueError("至少要保留一个主题（每个主题至少一条内容）")
    if len(cleaned) > _MAX_REFERENCE_TOPICS:
        raise ValueError(f"主题过多（上限 {_MAX_REFERENCE_TOPICS} 个）")
    if total_chars > _MAX_REFERENCE_CHARS:
        raise ValueError(f"内容过长（上限 {_MAX_REFERENCE_CHARS} 字）")
    return cleaned


def save_reference(
    settings,
    topics: Any,
    *,
    source: str = "本地编辑",
    updated_at: str = "",
    stale: bool = False,
    note: str = "",
) -> dict:
    """校验后写回 reference.json。

    先写临时文件再原子替换：写到一半断电不会留下半个 JSON，
    否则下次启动读到的就是坏文件、工具悄悄退回内置值。
    """
    cleaned = normalize_reference(topics)
    path = Path(getattr(settings, "reference_path", "") or "")
    if not str(path):
        raise ValueError("未配置 BI_REFERENCE_PATH，无法保存外部参考")

    doc = {
        "source": (str(source or "").strip() or "本地编辑")[:200],
        "updated_at": (str(updated_at or "").strip() or time.strftime("%Y-%m-%d"))[:32],
        "stale": bool(stale),
        "note": str(note or "")[:2000],
        "topics": cleaned,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    # 按 mtime 的缓存在这里手工失效，省掉「写完还读到旧值」的一瞬
    _REF_CACHE.pop(str(path), None)
    return doc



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
        # 专属规则优先，全局 faq.md 兜底：规则跨库通用，但不同库的口径会冲突，
        # 所以每条结果都带 scope，让模型知道「这条依据来自本数据集还是全局默认」。
        settings = getattr(runtime, "settings", None)
        own_raw = getattr(runtime, "knowledge_path", None)
        own = Path(own_raw) if own_raw else None
        glob = Path(getattr(settings, "knowledge_path", "") or "")
        if own and own.exists():
            path, scope = own, "dataset"
        elif glob and glob.exists():
            path, scope = glob, "global"
        else:
            return json.dumps(
                {"status": "no_knowledge", "documents": [], "scope": "none",
                 "reason": f"规则文档不存在：未找到 {own or glob}"},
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
        payload = {
            "status": "ok" if scored else "no_match",
            "documents": [
                {"title": s["title"], "text": s["text"][:600], "score": round(score, 3)}
                for score, _, s in scored[:3]
            ],
            "source": str(path.name),
            "dataset": getattr(runtime, "namespace", ""),
            "scope": scope,
        }
        if scope == "global":
            # 兜底命中不等于「适用于当前库」：不提示，模型会把零售规则套到采购数据上
            payload["note"] = (
                "当前数据集没有专属规则，以下取自全局规则库，未必适用于本数据集；"
                "回答时请说明依据来自全局规则，并提示用户确认口径。"
            )
        return json.dumps(payload, ensure_ascii=False)

    def lookup_reference(topic: str) -> str:
        """查系统外的参考数据；命中不到就明说，不要猜。"""
        topics, meta = load_reference(getattr(runtime, "settings", None))
        key = str(topic or "").strip()
        if not key:
            return json.dumps(
                {"status": "not_found", "available": sorted(topics), **meta},
                ensure_ascii=False,
            )
        for name, entries in topics.items():
            if name in key or key in name:
                return json.dumps(
                    {"status": "ok", "topic": name, "entries": entries, **meta},
                    ensure_ascii=False,
                )
        return json.dumps(
            {"status": "not_found", "topic": key, "available": sorted(topics),
             "hint": "没有该主题的参考数据，不要自行编造数值", **meta},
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
