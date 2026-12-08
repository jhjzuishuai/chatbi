# -*- coding: utf-8 -*-
"""LangGraph 编排层：Schema 检索 -> SQL 生成 -> 安全校验 -> 自纠重写 -> 执行/拦截 -> 汇总。

相比上游 query_service.py 的线性函数，本图：
- 把「校验」做成条件边，不通过不会进入执行节点
- 新增 revise 节点与回环：可恢复的语法错误交回模型重写，形成真正的 Agent 决策闭环
- 安全类错误（DDL/越权表/多语句）立即 reject，不给模型重试绕过护栏的机会
- 每个节点把名字写进 steps，attempts/corrections 记录完整重试轨迹
- 支持外部 db_path / notes_path / namespace，切换数据集时热重建
"""
from __future__ import annotations

import re
from pathlib import Path
import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .config import Settings
from .datasource import SQLiteSource
from .db import init_sample_db
from .llm import OUT_OF_SCOPE_REASON, OUT_OF_SCOPE_SQL, build_generator, revise_sql
from .schema_store import SchemaStore, build_schema_store
from . import observability
from .sql_guard import (
    execute_readonly, extract_tables, intent_check, recoverable, syntax_check,
    validate_sql,
)
from .sql_risk import analyze_sql


class BIState(TypedDict, total=False):
    question: str
    schema_docs: list[dict]
    sql: str
    valid: bool
    reason: str
    columns: list[str]
    rows: list[dict[str, Any]]
    answer: str
    tables: list[str]
    steps: list[str]
    retry_count: int
    attempts: list[dict]
    corrections: list[dict]
    risk: dict
    risk_note: str


# SQL 里「按名称模糊匹配」的写法：col LIKE '%名称%'。
# 专门排掉单引号与百分号，既是为了抓住真正的名称过滤，也防止把字面量原样拼回
# 探测 SQL 时被引号截断（探测语句自己拼串，这里必须保证取出来的片段是安全的）。
_LIKE_NAME_RE = re.compile(r"([A-Za-z_][\w]*)\s+LIKE\s+'%([^%']{1,40})%'", re.IGNORECASE)


def like_name_filters(sql: str) -> list[tuple[str, str]]:
    """取出 SQL 里所有 (列名, 名称片段)，用于事后确认这个名称到底存不存在。"""
    return [(m.group(1), m.group(2)) for m in _LIKE_NAME_RE.finditer(sql or "")]


class BIRuntime:
    """对外只暴露 query() / rebuild_schema()，隐藏图细节。"""

    def __init__(
        self,
        settings: Settings,
        db_path: str | Path | None = None,
        notes_path: str | Path | None = None,
        namespace: str | None = None,
        source=None,
        knowledge_path: str | Path | None = None,
    ) -> None:
        self.settings = settings
        if source is not None:
            # 外部数据源（MySQL 直连）：没有本地库文件，不做初始化
            self.source = source
            self.db_path = getattr(source, "db_path", None)
            # 传进来的是 SQLite 数据源但库文件还不存在时，仍然要建样例库，
            # 否则只读连接会直接报 unable to open database file
            if self.db_path is not None and not Path(self.db_path).exists():
                init_sample_db(self.db_path)
            self.notes_path = (
                Path(notes_path) if notes_path
                else getattr(source, "notes_path", None)
            )
        else:
            self.db_path = Path(db_path or settings.db_path)
            if not self.db_path.exists():
                init_sample_db(self.db_path)
            self.notes_path = Path(notes_path or settings.schema_notes)
            self.source = SQLiteSource(self.db_path, self.notes_path)

        # 模型看到的表名保留原始大小写；白名单比对统一小写
        self.table_names = self.source.tables()
        self.allowed_tables = {t.lower() for t in self.table_names}
        self.namespace = namespace or (
            Path(self.db_path).stem if self.db_path else "remote"
        )
        self.schema = build_schema_store(
            settings, self.db_path, self.notes_path, self.namespace, source=self.source
        )
        # 业务规则文档的「候选路径」：专属文件不存在时由工具层回退到全局 faq.md。
        # 存候选而不是解析结果，是为了「往目录里丢文件」能立刻生效，不用重启。
        # 没传就保持 None：表示没有数据集概念，工具层直接用全局规则库。
        self.knowledge_path = Path(knowledge_path) if knowledge_path else None
        self.relations = self.schema.relations
        self.generator = build_generator(
            settings, self.table_names, dialect=getattr(self.source, "dialect", "sqlite")
        )
        self.max_retries = max(0, min(int(settings.max_retries), 5))
        self.graph = self._build_graph()

    # ------------------------------------------------------------ 节点
    def _retrieve(self, state: BIState) -> dict:
        # 不传 k：表级下 k 是「选几张表」，该由 table_k 决定；写死 top_k=4 会把
        # 默认的 15 张表压成 4 张，文档里的数字和线上行为就对不上了。
        docs = self.schema.retrieve(state["question"])
        tables: list[str] = []
        for d in docs:
            for t in d["tables"]:
                if t not in tables:
                    tables.append(t)
        return {
            "schema_docs": docs,
            "tables": tables,
            "steps": state.get("steps", []) + ["retrieve_schema"],
        }

    def _generate(self, state: BIState) -> dict:
        context = SchemaStore.context(state.get("schema_docs", []))
        sql = self.generator.generate(state["question"], context)
        return {"sql": sql, "steps": state["steps"] + ["generate_sql"]}

    def _validate(self, state: BIState) -> dict:
        # 模型判定「问题与当前数据集无关」：直接拒绝，不进自纠回环。
        # reason 不含「语法」，recoverable() 返回 False -> 走 reject。
        if state.get("sql") == OUT_OF_SCOPE_SQL:
            return {
                "valid": False,
                "reason": OUT_OF_SCOPE_REASON,
                "sql": "",
                "steps": state["steps"] + ["validate"],
            }
        ok, reason, normalized = validate_sql(
            state["sql"], self.allowed_tables, self.settings.row_limit
        )
        if ok:
            # 排序 / 行数这类「答非所问」在语法预检之前拦：不通过就让 revise 带原因重写
            ok, reason = intent_check(state["question"], state["sql"])
        if ok:
            ok, reason = syntax_check(normalized, source=self.source)
        return {
            "valid": ok,
            "reason": reason,
            "sql": normalized if ok else state["sql"],
            "steps": state["steps"] + ["validate"],
        }

    def _revise(self, state: BIState) -> dict:
        """Agent 自纠：把错误 SQL 与失败原因回灌给模型，让它重写后再校验。"""
        bad = state.get("sql", "")
        reason = state.get("reason", "")
        context = SchemaStore.context(state.get("schema_docs", []))
        new_sql = revise_sql(self.generator, state["question"], context, bad, reason)
        round_no = state.get("retry_count", 0) + 1
        return {
            "sql": new_sql,
            "valid": False,
            "reason": "",
            "retry_count": round_no,
            "attempts": state.get("attempts", []) + [
                {"round": round_no, "sql": bad, "reason": reason,
                 "recoverable": True, "revised_to": new_sql}
            ],
            "corrections": state.get("corrections", []) + [
                {"round": round_no, "strategy": "llm-rewrite" if self.settings.mode == "live"
                 else "rule-fallback", "sql": new_sql}
            ],
            "steps": state["steps"] + ["revise"],
        }

    def _execute(self, state: BIState) -> dict:
        # 执行前先做一次口径风险体检：语法没错、能跑出数，不代表数字是对的
        risk, note = {}, ""
        try:
            analysis = analyze_sql(state["sql"], self.source, self.relations)
            risk, note = analysis.to_dict(), analysis.summary()
        except Exception:
            pass
        cols, rows = execute_readonly(
            state["sql"], self.db_path,
            row_limit=self.settings.row_limit, timeout=self.settings.query_timeout,
            source=self.source,
        )
        return {
            "columns": cols,
            "rows": rows,
            "risk": risk,
            "risk_note": note,
            "steps": state["steps"] + ["execute"],
        }

    def _reject(self, state: BIState) -> dict:
        return {
            "answer": f"已拦截，未执行该 SQL：{state['reason']}",
            "columns": [],
            "rows": [],
            "steps": state["steps"] + ["reject"],
        }

    def _missing_names(self, sql: str) -> list[str]:
        """结果为 0 时回头确认：是「这个条件没数据」，还是「库里根本没这个东西」。

        为什么非查这一下：模型对不存在的名称会照写 LIKE，聚合函数再兜一个 0，
        最后交出来一句「销售额 = 0」。用户看到的是一个数字，而不是「没有这家店」，
        这是最容易让人信错的答案之一。值域文档里写了「查不到就是没有」，
        但答案由模板拼、不由模型写，所以必须在代码里补这一步。

        只在结果为空/全 0 时调用，每条名称一条 LIMIT 1 的探测，代价可忽略；
        探测只要出错就放弃结论（返回空），宁可少提示一句，也不给错误提示。
        """
        pairs = like_name_filters(sql)
        if not pairs:
            return []
        tables = sorted(extract_tables(sql))
        column_cache: dict[str, set[str]] = {}
        missing: list[str] = []
        for col, name in pairs:
            hit = False
            for table in tables:
                if table not in column_cache:
                    try:
                        column_cache[table] = {c.name for c in self.source.columns(table)}
                    except Exception:
                        column_cache[table] = set()
                if col not in column_cache[table]:
                    continue
                probe = (
                    f"SELECT 1 AS hit FROM {self.source.quote(table)} "
                    f"WHERE {self.source.quote(col)} LIKE '%{name}%' LIMIT 1"
                )
                try:
                    _, rows = self.source.execute(probe, limit=1)
                except Exception:
                    return []
                if rows:
                    hit = True
                    break
            if not hit:
                missing.append(name)
        return missing

    def _summarize(self, state: BIState) -> dict:
        rows = state.get("rows", [])
        cols = state.get("columns", [])
        if not rows:
            body = "查询执行成功，但没有返回数据。"
        elif len(rows) == 1 and len(cols) == 1:
            body = f"查询结果：{cols[0]} = {list(rows[0].values())[0]}"
        else:
            preview = "；".join(
                "，".join(f"{k}={v}" for k, v in row.items()) for row in rows[:3]
            )
            body = (f"共返回 {len(rows)} 行：{preview}" if len(rows) <= 3
                    else f"共返回 {len(rows)} 行，前 3 行：{preview}")
        # 参考表只列 SQL 里真正用到的：表级检索会选中十几张候选表，
        # 把候选表全列出来会让用户以为查询动了那么多张表
        used = extract_tables(state.get("sql") or "") if state.get("sql") else set()
        ordered = [t for t in state.get("tables", []) if t in used] or sorted(used)
        refs = "、".join(ordered) or "无"
        answer = f"{body}\n参考表：{refs}"
        # 空结果 / 全 0 时补一句人话：0 到底是「没数据」还是「没这个东西」。
        # 没有这一句，用户会把「查不到这家店」读成「这家店销售额是 0」。
        empty = not rows or (
            len(rows) == 1 and all(v in (0, 0.0, "0", None) for v in rows[0].values())
        )
        if empty:
            missing = self._missing_names(state.get("sql") or "")
            if missing:
                names = "、".join(f"「{m}」" for m in missing)
                answer += (f"\n说明：本库里查不到{names}这条记录（已回查原始数据确认），"
                           "结果为 0 是名称没有匹配上，不是该名称的数值为 0。")
        if state.get("retry_count"):
            answer += f"\n（Agent 自纠 {state['retry_count']} 次后成功）"
        # 口径风险放在结果最前面：数字可能不可信时，先说清楚比给个漂亮数字更重要
        note = state.get("risk_note") or ""
        if note:
            answer = f"{note}\n\n{answer}"
        return {"answer": answer, "steps": state["steps"] + ["summarize"]}

    # ------------------------------------------------------------ 组图
    def _route_after_validate(self, state: BIState) -> str:
        if state.get("valid"):
            return "execute"
        # 只有可恢复错误且没超预算，才让 Agent 再试一次
        if (
            recoverable(state.get("reason", ""))
            and state.get("retry_count", 0) < self.max_retries
        ):
            return "revise"
        return "reject"

    def _build_graph(self):
        builder = StateGraph(BIState)
        for name, fn in (
            ("retrieve_schema", self._retrieve),
            ("generate_sql", self._generate),
            ("validate", self._validate),
            ("revise", self._revise),
            ("execute", self._execute),
            ("reject", self._reject),
            ("summarize", self._summarize),
        ):
            builder.add_node(name, fn)

        builder.add_edge(START, "retrieve_schema")
        builder.add_edge("retrieve_schema", "generate_sql")
        builder.add_edge("generate_sql", "validate")
        builder.add_conditional_edges(
            "validate", self._route_after_validate,
            {"execute": "execute", "revise": "revise", "reject": "reject"},
        )
        builder.add_edge("revise", "validate")      # 回环：重写后重新校验
        builder.add_edge("execute", "summarize")
        builder.add_edge("reject", END)
        builder.add_edge("summarize", END)
        return builder.compile()

    # ------------------------------------------------------------ 对外接口
    def initial_state(self, question: str) -> dict:
        return {
            "question": str(question or "").strip(),
            "schema_docs": [], "sql": "", "valid": False, "reason": "",
            "columns": [], "rows": [], "answer": "", "tables": [], "steps": [],
            "retry_count": 0, "attempts": [], "corrections": [],
            "risk": {}, "risk_note": "",
        }

    def result_from_state(self, result: dict) -> dict:
        status = "ok" if result.get("valid") and "execute" in result.get("steps", []) else "blocked"
        return {
            "question": result.get("question", ""),
            "status": status,
            "sql": result.get("sql", ""),
            "answer": result.get("answer", ""),
            "columns": result.get("columns", []),
            "rows": result.get("rows", []),
            "tables": result.get("tables", []),
            "steps": result.get("steps", []),
            "reason": result.get("reason", ""),
            "mode": self.settings.mode,
            "generator": self.generator.name,
            "retry_count": result.get("retry_count", 0),
            "attempts": result.get("attempts", []),
            "corrections": result.get("corrections", []),
            "agent_mode": self.settings.agent_mode,
            "rag_backend": self.schema.backend,
            "risk": result.get("risk", {}),
            "source": getattr(self.source, "kind", "sqlite"),
        }

    def query(self, question: str) -> dict:
        # 用「调用前后累计值相减」算这一次查询的消耗：自纠会多调一轮模型，
        # 只统计 generate 会漏掉重试成本，而重试恰恰是最花钱的部分。
        snapshot = getattr(self.generator, "usage_snapshot", None)
        before = snapshot() if callable(snapshot) else None
        started = time.perf_counter()
        with observability.span(
            "bi.workflow", run_type="chain", inputs={"question": question}
        ) as trace:
            result = self.graph.invoke(
                self.initial_state(question),
                config={"recursion_limit": 25},
            )
            out = self.result_from_state(result)
            out["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            if before is not None:
                after = snapshot()
                out["usage"] = {
                    "llm_calls": after["calls"] - before["calls"],
                    "input_tokens": after["input_tokens"] - before["input_tokens"],
                    "output_tokens": after["output_tokens"] - before["output_tokens"],
                    "total_tokens": after["total_tokens"] - before["total_tokens"],
                    "estimated_calls": after["estimated_calls"] - before["estimated_calls"],
                    "llm_ms": round(after["ms"] - before["ms"], 1),
                }
            trace.log(
                status=out.get("status"),
                sql=out.get("sql"),
                rows=len(out.get("rows") or []),
                attempts=out.get("retry_count"),
                elapsed_ms=out.get("elapsed_ms"),
                usage=out.get("usage"),
            )
            return observability.attach(out, trace)

    def rebuild_schema(self, notes_path: str | Path | None = None) -> dict:
        """口径文档更新后热重建 RAG 索引，无需重启服务。"""
        out = self.schema.rebuild(notes_path or self.notes_path)
        self.relations = self.schema.relations
        self.table_names = self.source.tables()
        self.allowed_tables = {t.lower() for t in self.table_names}
        return out
