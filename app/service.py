# -*- coding: utf-8 -*-
"""服务层：把编排、会话、缓存、审计、数据字典、图表推荐、评测、
数据集管理、ReAct Agent 拼成一个系统。

对上（API / 前端）只暴露语义化方法；对下所有状态都收在这里，
换存储、换图实现、换数据集时不用改接口。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from .agent_eval import evaluate_trajectories
from .audit import AuditLog, reason_label
from .benchmark import sweep
from .cache import QueryCache, cacheable, strip_runtime_fields
from .catalog import DataCatalog
from .config import Settings, settings as global_settings
from .conversation import ConversationStore, Turn, rewrite
from .datasource import build_source
from .db import HistoryStore
from .embeddings import HashEmbeddings
from .evaluate import evaluate_schema, evaluate_sql
from .graph import BIRuntime
from .hitl import ApprovalStore, execute as execute_proposal
from .ingest import DatasetManager
from .memory import LongTermMemory
from .react_agent import ReactBIAgent
from .schema_store import SchemaStore
from .stream import iter_events
from .tools import load_reference, save_reference
from .viz import recommend
from langchain_core.vectorstores import InMemoryVectorStore


class ChatBIService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.datasets = DatasetManager(
            settings.datasets_dir, settings.db_path, settings.schema_notes,
            max_rows=settings.max_upload_rows,
            knowledge_dir=settings.knowledge_dir,
        )
        # 测试用自定义 Settings（db_path 指向 tmp）时不读注册表，避免串库
        self._registry_enabled = (
            Path(settings.db_path).resolve() == Path(global_settings.db_path).resolve()
        )
        if self._registry_enabled:
            self.active_dataset = self.datasets.current()["id"]
            spec = self.datasets.source_spec(self.active_dataset)
        else:
            spec = {
                "type": "sqlite",
                "db_path": str(settings.db_path),
                "notes_path": str(settings.schema_notes),
            }
            self.active_dataset = Path(settings.db_path).stem

        source = build_source(spec)
        self.active_source = source
        db_raw = getattr(source, "db_path", None)
        notes_raw = getattr(source, "notes_path", None)
        self.active_db_path = Path(db_raw) if db_raw else None
        self.active_notes_path = Path(notes_raw) if notes_raw else None

        self.runtime = BIRuntime(
            settings,
            db_path=self.active_db_path,
            notes_path=self.active_notes_path,
            namespace=self.active_dataset,
            source=source,
            knowledge_path=self._knowledge_for(self.active_dataset),
        )
        self.store = HistoryStore(settings.history_path)
        self._results: dict[str, tuple[list[str], list[dict[str, Any]]]] = {}
        self.cache = QueryCache(settings.cache_ttl, settings.cache_size)
        self.conversations = ConversationStore(settings.max_turns)
        self.audit = AuditLog(settings.audit_path)
        # 长期记忆（偏好 + 摘要）与确认提案都落盘：重启后会话背景不丢，待确认动作也还在
        self.memory = LongTermMemory(settings.memory_path)
        self.approvals = ApprovalStore(settings.approval_path)
        self.catalog = DataCatalog(
            self.active_db_path, self.active_notes_path, self.runtime.schema.items,
            source=source,
        )
        self.react = ReactBIAgent(
            settings, self.runtime,
            memory=self.memory, approvals=self.approvals,
            on_approve=self._approve_proposal,
        )

    # ------------------------------------------------------------ 问答主链路
    def record(self, result: dict, original_question: str, thread_id: str | None = None) -> dict:
        """统一落库：查询历史 + 安全审计 + 会话记忆 + 图表推荐。"""
        columns = result.get("columns", [])
        rows = result.get("rows", [])
        trace_id = self.store.add(
            question=original_question,
            sql=result.get("sql", ""),
            status=result.get("status", "blocked"),
            row_count=len(rows),
            reason=result.get("reason", ""),
        )
        result["trace_id"] = trace_id
        self._results[trace_id] = (columns, rows)
        self.audit.record(
            question=original_question,
            sql=result.get("sql", ""),
            status=result.get("status", "blocked"),
            reason=result.get("reason", ""),
            trace_id=trace_id,
            source=stream_or_api(result),
            dataset=self.active_dataset,
        )
        if thread_id:
            self.conversations.append(
                thread_id,
                Turn(
                    question=original_question,
                    rewritten=result.get("question", original_question),
                    sql=result.get("sql", ""),
                    tables=result.get("tables", []),
                    answer=result.get("answer", ""),
                    status=result.get("status", "blocked"),
                ),
            )
            # 每轮落库后把较早的对话压成摘要：ConversationStore 只保留最近 N 轮原文，
            # 被挤出去的内容先在这儿留一份，否则「上次那个口径」就真丢了
            compacted = self.memory.compact(
                thread_id,
                self.conversations.turns(thread_id),
                keep=self.settings.memory_keep_turns,
            )
            if compacted.get("compacted"):
                result["memory_compacted"] = compacted["dropped"]
        result["chart"] = recommend(columns, rows)
        result["thread_id"] = thread_id
        return result

    def ask(
        self,
        question: str,
        thread_id: str | None = None,
        use_cache: bool = True,
    ) -> dict:
        original = str(question or "").strip()
        history = self.conversations.turns(thread_id) if thread_id else []
        rewritten, changed = rewrite(original, history)
        if thread_id:
            # 只记「以后 / 默认 / 一律」这类显式表达，不从普通问句里猜偏好
            self.memory.observe(thread_id, original)

        # 缓存键带上编排路径：workflow 与 react 对同一问题的结果不能互相复用
        key = QueryCache.make_key(
            f"{self.active_dataset}|{self.settings.agent_mode}|{rewritten}",
            self.settings.mode, self.retrieval_signature(),
        )
        hit = self.cache.get(key) if use_cache else None
        t0 = time.perf_counter()
        if hit is not None:
            result = {**hit, "cached": True}
        else:
            result = self._run_query(rewritten)
            if cacheable(result):
                self.cache.set(key, strip_runtime_fields(result))
            result["cached"] = False
        result["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["original_question"] = original
        result["rewritten"] = rewritten
        result["followup"] = changed
        result["reason_label"] = reason_label(result.get("reason", ""))
        result["dataset"] = self.active_dataset
        return self.record(result, original, thread_id)

    # ---------------------------------------------------------------- 编排分流
    _TABLE_RE = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)

    def _run_query(self, question: str) -> dict:
        """BI_AGENT_MODE=react 时 /query 也交给模型自主选工具；默认走五节点工作流。

        这个开关以前只出现在展示字段里，是个假开关；现在两条路径由配置真实决定。
        SSE 流式接口仍是节点级事件，固定走工作流（ReAct 没有节点级进度）。
        """
        if self.settings.agent_mode == "react":
            return self._query_via_react(question)
        return self.runtime.query(question)

    def _extract_from_trajectory(self, trajectory: list[dict]) -> tuple[str, list, list, list]:
        """从 ReAct 轨迹里取出模型实际执行的 SQL 与结果行，映射成 /query 的字段。"""
        sql, columns, rows = "", [], []
        for step in trajectory:
            if step.get("kind") == "decision":
                for call in step.get("calls", []):
                    if call.get("name") == "run_readonly_sql":
                        sql = str((call.get("args") or {}).get("sql") or sql)
            elif step.get("kind") == "tool_result" and step.get("name") == "run_readonly_sql":
                try:
                    payload = json.loads(step.get("content") or "{}")
                except (ValueError, TypeError):
                    payload = {}
                if payload.get("status") == "ok":
                    sql = payload.get("sql") or sql
                    columns = payload.get("columns") or []
                    rows = payload.get("rows") or []
        tables = sorted({t.lower() for t in self._TABLE_RE.findall(sql)}) if sql else []
        return sql, columns, rows, tables

    def _query_via_react(self, question: str) -> dict:
        """把 ReAct 结果映射成 /query 的响应结构，前端「智能问答」无需改动。"""
        out = self.react.chat(question, f"react-{uuid.uuid4().hex[:10]}")
        common = {
            "question": question,
            "mode": self.settings.mode,
            "generator": self.runtime.generator.name,
            "retry_count": 0,
            "attempts": [],
            "corrections": [],
            "agent_mode": "react",
            "rag_backend": self.runtime.schema.backend,
            "trajectory": out.get("trajectory", []),
            "tools_used": out.get("tools_used", []),
            "source": "react-agent",
            "react_status": out.get("status", "unknown"),
        }
        if out.get("status") == "unavailable":
            reason = out.get("reason", "ReAct Agent 不可用")
            return {
                **common,
                "status": "unavailable",
                "sql": "", "columns": [], "rows": [], "tables": [],
                "steps": [], "answer": reason, "reason": reason,
            }
        sql, columns, rows, tables = self._extract_from_trajectory(
            out.get("trajectory", [])
        )
        # 轨迹里的 tool_result 被截断到 800 字用于展示，解析它拿不到行。
        # ReAct Agent 会额外返回一份未截断的 sql_result，优先用它。
        sql_result = out.get("sql_result") or {}
        if sql_result.get("status") == "ok":
            sql = sql_result.get("sql") or sql
            columns = sql_result.get("columns") or columns
            rows = sql_result.get("rows") or rows
            if sql:
                tables = sorted({
                    t.lower() for t in self._TABLE_RE.findall(sql)
                })
        steps = ["react-agent"] + [
            f"react:{s.get('kind', '')}" for s in out.get("trajectory", [])
        ]
        return {
            **common,
            "status": "ok" if out.get("status") == "ok" else out.get("status", "no_answer"),
            "sql": sql,
            "answer": out.get("answer", ""),
            "columns": columns,
            "rows": rows,
            "tables": tables,
            "steps": steps,
            "reason": "",
            "thread_id": out.get("thread_id"),
        }

    def stream(self, question: str, thread_id: str | None = None):
        """产出 SSE 事件；最后一条 done 会顺带完成落库。"""
        original = str(question or "").strip()
        history = self.conversations.turns(thread_id) if thread_id else []
        rewritten, changed = rewrite(original, history)
        for event in iter_events(self.runtime, rewritten):
            if event["event"] == "done":
                result = event["result"]
                result["original_question"] = original
                result["rewritten"] = rewritten
                result["followup"] = changed
                result["cached"] = False
                result["_source"] = "stream"
                result["dataset"] = self.active_dataset
                result["reason_label"] = reason_label(result.get("reason", ""))
                event["result"] = self.record(result, original, thread_id)
            yield event

    # ------------------------------------------------------------ 数据集
    def _rebuild_runtime(self, dataset_id: str, spec: dict | None = None) -> None:
        """切换数据集的核心：重建数据源 / 图 / RAG 索引 / 白名单 / 字典 / Agent / 缓存。"""
        if spec is None:
            spec = (
                self.datasets.source_spec(dataset_id)
                if self._registry_enabled else {
                    "type": "sqlite",
                    "db_path": str(self.settings.db_path),
                    "notes_path": str(self.settings.schema_notes),
                }
            )

        # 切换前释放上一个数据源的连接（MySQL 是复用的长连接，不释放会泄漏）
        old = getattr(self, "active_source", None)
        if old is not None and hasattr(old, "close"):
            try:
                old.close()
            except Exception:
                pass

        source = build_source(spec)
        self.active_source = source
        db_raw = getattr(source, "db_path", None)
        notes_raw = getattr(source, "notes_path", None)
        self.active_db_path = Path(db_raw) if db_raw else None
        self.active_notes_path = Path(notes_raw) if notes_raw else None
        self.active_dataset = dataset_id
        self.runtime = BIRuntime(
            self.settings,
            db_path=self.active_db_path,
            notes_path=self.active_notes_path,
            namespace=dataset_id,
            source=source,
            knowledge_path=self._knowledge_for(dataset_id),
        )
        self.catalog = DataCatalog(
            self.active_db_path, self.active_notes_path, self.runtime.schema.items,
            source=source,
        )
        # 换数据集必须换 Agent：工具与提示词都绑在上一套表上。
        # 代价是旧会话的 checkpointer 一起没了，未确认的提案需要重新发起——
        # 这比「用旧表结构继续问新库」安全得多。
        self.react = ReactBIAgent(
            self.settings, self.runtime,
            memory=self.memory, approvals=self.approvals,
            on_approve=self._approve_proposal,
        )
        self.cache.clear()          # 不同数据集的查询结果绝不能复用

    def datasets_view(self) -> dict:
        source = getattr(self.runtime, "source", None)
        return {
            "active": self.active_dataset,
            "items": self.datasets.list(),
            "max_rows": self.settings.max_upload_rows,
            "current": {
                "id": self.active_dataset,
                "tables": sorted(self.runtime.allowed_tables),
                "indexed_documents": len(self.runtime.schema),
                "relations": len(getattr(self.runtime, "relations", [])),
                "source_kind": getattr(source, "kind", "sqlite"),
                "source_label": getattr(source, "label", ""),
                "dialect": getattr(source, "dialect", "sqlite"),
            },
        }

    def dataset_detail(self, dataset_id: str) -> dict | None:
        item = self.datasets.get(dataset_id)
        if item is None:
            return None
        try:
            relations_text = self.datasets.relation_text(dataset_id)
        except ValueError:
            relations_text = ""
        try:
            ddl_text = self.datasets.ddl_text(dataset_id)
        except ValueError:
            ddl_text = ""
        detail = {**item, "preview": self.datasets.preview(dataset_id),
                  "active": dataset_id == self.active_dataset,
                  "relations_text": relations_text, "ddl_text": ddl_text}
        # 只有当前数据集才有「这些关系是怎么来的」可看
        if dataset_id == self.active_dataset:
            schema = getattr(self.runtime, "schema", None)
            if schema is not None:
                detail["relation_sources"] = schema.relation_summary()
                detail["relation_notes"] = list(getattr(schema, "relation_notes", []))
        return detail

    def import_dataset(self, payload: dict) -> dict:
        meta = self.datasets.import_dataset(
            name=payload.get("name", ""),
            fmt=payload.get("format", "csv"),
            content=payload.get("content", ""),
            table=payload.get("table") or None,
            notes=payload.get("notes", ""),
        )
        # 导入成功后自动激活，方便「上传 -> 提问」一步演示
        self.datasets.activate(meta["id"])
        self._rebuild_runtime(meta["id"])
        return {**meta, "activated": True, **self._rebuild_summary()}

    # ------------------------------------------------------------ 直连数据库
    def test_connection(self, payload: dict) -> dict:
        """连接自检：不注册，只回报能不能连、库里有什么、账号是否只读。"""
        return self.datasets.test_mysql(
            host=payload.get("host", "127.0.0.1"),
            port=int(payload.get("port", 3306)),
            user=payload.get("user", "root"),
            password=payload.get("password", ""),
            database=payload.get("database", ""),
        )

    def connect_database(self, payload: dict) -> dict:
        """注册一个 MySQL 库为数据集，并立即切换过去。"""
        meta = self.datasets.connect_mysql(
            name=payload.get("name", ""),
            host=payload.get("host", "127.0.0.1"),
            port=int(payload.get("port", 3306)),
            user=payload.get("user", "root"),
            password=payload.get("password", ""),
            database=payload.get("database", ""),
            notes=payload.get("notes", ""),
        )
        self.datasets.activate(meta["id"])
        self._rebuild_runtime(meta["id"])
        return {**meta, "activated": True, **self._rebuild_summary()}

    def activate_dataset(self, dataset_id: str) -> dict | None:
        try:
            meta = self.datasets.activate(dataset_id)
        except ValueError:
            return None
        self._rebuild_runtime(dataset_id)
        return {**meta, **self._rebuild_summary()}

    def delete_dataset(self, dataset_id: str) -> dict:
        was_active = dataset_id == self.active_dataset
        ok = self.datasets.delete(dataset_id)
        if ok:
            # 同步清理该数据集在向量库里的 namespace。以前只删了目录和注册记录，
            # 反复「导入 -> 删除」会在 vectors.db 里累积孤儿向量。
            store = self.runtime.schema.vectorstore
            if hasattr(store, "delete_namespace"):
                store.delete_namespace(dataset_id)
        if ok and was_active:
            self._rebuild_runtime("builtin")
        return {"deleted": ok, "active": self.active_dataset}

    def update_notes(self, dataset_id: str, notes: str) -> dict | None:
        try:
            meta = self.datasets.update_notes(dataset_id, notes)
        except ValueError:
            return None
        return self._after_doc_change(dataset_id, meta)

    def update_relations(self, dataset_id: str, text: str) -> dict | None:
        """人工声明关系：写完立刻重建索引，检索里就能看到新关系。"""
        try:
            meta = self.datasets.update_relations(dataset_id, text)
        except ValueError:
            return None
        return self._after_doc_change(dataset_id, meta)

    def update_ddl(self, dataset_id: str, text: str) -> dict | None:
        """上传建表语句：只取外键约束，补线上库没有的那部分。"""
        try:
            meta = self.datasets.update_ddl(dataset_id, text)
        except ValueError:
            return None
        return self._after_doc_change(dataset_id, meta)

    def _after_doc_change(self, dataset_id: str, meta: dict) -> dict:
        """口径 / 关系 / DDL 三种文档改完走同一条路：重建索引、重挂目录、清缓存。"""
        if dataset_id == self.active_dataset:
            self.runtime.rebuild_schema(Path(meta["notes_path"]))
            self.catalog = DataCatalog(
                self.active_db_path, self.active_notes_path, self.runtime.schema.items,
                source=self.active_source,
            )
            self.cache.clear()
        return {"dataset": dataset_id, **self._rebuild_summary()}

    # ------------------------------------------------------------ 业务规则文档
    def _knowledge_for(self, dataset_id: str) -> Path:
        """专属规则文件的候选路径；文件不存在时由工具层回退到全局 faq.md。"""
        try:
            return self.datasets.knowledge_path_for(dataset_id)
        except (ValueError, OSError):
            return self.settings.knowledge_path

    def dataset_knowledge(self, dataset_id: str) -> dict | None:
        try:
            data = self.datasets.knowledge_text(dataset_id)
        except ValueError:
            return None
        data["active"] = dataset_id == self.active_dataset
        data["global_path"] = str(self.settings.knowledge_path)
        return data

    def update_knowledge(self, dataset_id: str, text: str) -> dict | None:
        """写入 / 清空专属规则。不重建索引：检索是查询时读文件，写完立刻生效。"""
        if self.datasets.get(dataset_id) is None:
            return None
        self.datasets.update_knowledge(dataset_id, text)
        if dataset_id == self.active_dataset:
            self.runtime.knowledge_path = self.datasets.knowledge_path_for(dataset_id)
            self.cache.clear()
        return {"dataset": dataset_id, "knowledge": self.dataset_knowledge(dataset_id)}

    # ------------------------------------------------------------ 外部参考
    def reference_document(self) -> dict:
        """系统外的参考数据（汇率/单位/节假日/税率）：连同来源与实际生效的路径一起给前端。

        注意返回的 topics 可能是文件里的，也可能是内置兜底值 —— 两者都带 meta.source，
        前端据此显示「当前用的是哪一份」，避免用户在页面上改了半天空值。
        """
        topics, meta = load_reference(self.settings)
        path = Path(getattr(self.settings, "reference_path", "") or "")
        return {
            "topics": topics,
            "meta": meta,
            "path": str(path),
            "exists": bool(str(path)) and path.exists(),
            "using_builtin": meta.get("source") == "builtin-reference",
        }

    def update_reference(self, payload: dict) -> dict:
        """前端保存外部参考：校验 → 原子写盘 → 立刻回读，返回的就是下次问答会用的值。"""
        doc = save_reference(
            self.settings,
            payload.get("topics") or {},
            source=payload.get("source") or "",
            updated_at=payload.get("updated_at") or "",
            stale=bool(payload.get("stale")),
            note=payload.get("note") or "",
        )
        return {"ok": True, "saved": doc["topics"], **self.reference_document()}

    def _rebuild_summary(self) -> dict:
        source = getattr(self.runtime, "source", None)
        return {
            "active": self.active_dataset,
            "tables": sorted(self.runtime.allowed_tables),
            "indexed_documents": len(self.runtime.schema),
            "relations": len(getattr(self.runtime, "relations", [])),
            "relation_sources": self.runtime.schema.relation_summary(),
            "relation_notes": list(getattr(self.runtime.schema, "relation_notes", [])),
            "rag_backend": self.runtime.schema.backend,
            "source_kind": getattr(source, "kind", "sqlite"),
            "source_label": getattr(source, "label", ""),
        }

    # ------------------------------------------------------------ Agent
    def agent_status(self) -> dict:
        return {**self.react.status(), "dataset": self.active_dataset}

    def agent_chat(self, question: str, thread_id: str | None = None) -> dict:
        tid = thread_id or f"react-{uuid.uuid4().hex[:10]}"
        self.memory.observe(tid, str(question or "").strip())
        out = self.react.chat(question, tid)
        self.audit.record(
            question=str(question or "").strip(), sql="", status=out["status"],
            reason=out.get("reason", ""), source="react-agent",
            dataset=self.active_dataset,
        )
        return out

    def agent_resume(self, thread_id: str, approved: bool) -> dict:
        """人工确认的回执：批准则执行提案，拒绝则作废并放模型继续对话。"""
        out = self.react.resume(thread_id, approved)
        self.audit.record(
            question=f"[confirm:{'approve' if approved else 'deny'}]",
            sql="", status=out.get("status", "unknown"),
            reason=str(out.get("confirmation", {}).get("reason", "")),
            source="hitl", dataset=self.active_dataset,
        )
        return out

    def _approve_proposal(self, proposal) -> dict:
        """确认之后真正执行写动作的唯一入口（供 Agent 的 gate 节点回调）。"""
        return execute_proposal(proposal, self.runtime, self.datasets)

    def agent_evaluate(self) -> dict:
        """轨迹评测：只看过程（工具选择 / 轮次 / 无效调用），不看答案对不对。

        每个用例用独立 thread_id：共用一个会让 8 条用例的对话历史互相污染，
        第二条问题会「记得」第一条查过的表，测出来的轮次全是错的。
        用毫秒时间戳也不行 —— 连续调用会撞在同一毫秒里。
        """
        return evaluate_trajectories(
            lambda q: self.react.chat(q, f"eval-{uuid.uuid4().hex[:8]}"),
            dataset=self.active_dataset,
        )

    def memory_view(self, thread_id: str) -> dict:
        return self.memory.snapshot(thread_id)

    def set_memory(self, thread_id: str, key: str, value: str) -> dict:
        return self.memory.set_preference(thread_id, key, value)

    def pending_approvals(self, thread_id: str | None = None) -> dict:
        return {"items": self.approvals.pending(thread_id)}

    # ------------------------------------------------------------ 查询类
    def history(self, limit: int = 20) -> list[dict]:
        return self.store.recent(limit)

    def metrics(self) -> dict:
        base = self.store.metrics()
        base.update(
            {
                "cache": self.cache.stats(),
                "conversations": len(self.conversations.threads()),
                "audit_events": self.audit.stats()["total"],
                "mode": self.settings.mode,
                "generator": self.runtime.generator.name,
                "agent_mode": self.settings.agent_mode,
                "dataset": self.active_dataset,
                "rag_backend": self.runtime.schema.backend,
            }
        )
        return base

    def schema(self) -> dict:
        return {
            "tables": self.runtime.schema.tables,
            "indexed_documents": len(self.runtime.schema),
            "allowed_tables": sorted(self.runtime.allowed_tables),
            "overview": self.catalog.overview(),
            "rag_backend": self.runtime.schema.backend,
        }

    def rag_view(self) -> dict:
        """RAG 配置与一次真实带分数的召回，前端「RAG 后端」面板用。"""
        backend = self.runtime.schema.backend
        sample = self.runtime.schema.retrieve_with_score("订单金额", k=3)
        store = self.runtime.schema.vectorstore
        return {
            "backend": backend,
            "documents": len(self.runtime.schema),
            "vector_count": store.count() if hasattr(store, "count") else None,
            "namespaces": store.namespaces() if hasattr(store, "namespaces") else [],
            "sample": sample,
            "documents_indexed": [
                {"index": i, "kind": d["kind"], "tables": d["tables"],
                 "text": d["text"][:160]}
                for i, d in enumerate(self.runtime.schema.items, 1)
            ],
        }

    def evaluate(self, k: int | None = None) -> dict:
        """检索评测：同时给出「当前策略」和「另一策略」的成绩，便于 A/B 对比。

        切换策略只是改检索层的开关，索引不用重建，所以两次评测共享同一份向量
        与 BM25 索引，差异完全来自融合方式。
        """
        store = self.runtime.schema
        saved = store.retrieval if store.retrieval in ("hybrid", "vector") else "vector"
        store.retrieval = saved
        current = evaluate_schema(store, k=k)
        other_mode = "vector" if saved == "hybrid" else "hybrid"
        store.retrieval = other_mode
        other = evaluate_schema(store, k=k)
        store.retrieval = saved
        return {
            "schema_retrieval": current,
            "retrieval_compare": {
                saved: {"recall_at_k": current["recall_at_k"], "mrr": current["mrr"]},
                other_mode: {"recall_at_k": other["recall_at_k"], "mrr": other["mrr"]},
            },
            "end_to_end": evaluate_sql(self.runtime),
            "rag_backend": store.backend,
        }

    def evaluate_embeddings(self, k: int = 4) -> dict:
        """对比不同 embedding / 向量库策略的召回质量，产出可引用的数字。

        offline 下扫描 hash 维度（真实可跑）；配置了语义 embedding 时，
        额外给出当前生产后端的成绩，形成「哈希基线 vs 语义向量」对比。
        """
        variants: list[dict] = []
        for dim in (64, 128, 256, 512):
            emb = HashEmbeddings(dim)
            store = SchemaStore(
                self.active_db_path, self.active_notes_path,
                dim=dim, top_k=k, embeddings=emb,
                vectorstore=InMemoryVectorStore(emb), namespace=f"eval-{dim}",
            )
            ev = evaluate_schema(store, k=k)
            variants.append({
                "strategy": f"hash-{dim}d+inmemory", "backend": "hash",
                "dim": dim, "semantic": False,
                "recall_at_k": ev["recall_at_k"], "mrr": ev["mrr"],
            })
        # 变体都是文档级（比的是 embedding 区分度，不是检索粒度），当前后端也临时降到
        # 文档级再比，否则两边口径不同，数字不可比
        live = self.runtime.schema
        saved_level = live.level
        live.level = "doc"
        try:
            current = evaluate_schema(live, k=k)
        finally:
            live.level = saved_level
        current_row = {
            "strategy": f"{self.runtime.schema.backend['embedding']['backend']}"
                        f"+{self.runtime.schema.backend['vectorstore']['backend']}",
            "backend": self.runtime.schema.backend["embedding"]["backend"],
            "dim": self.runtime.schema.backend["embedding"]["dim"],
            "semantic": self.runtime.schema.backend["embedding"]["semantic"],
            "recall_at_k": current["recall_at_k"], "mrr": current["mrr"],
            "current": True,
        }
        return {
            "k": k, "cases": current["cases"],
            "variants": variants, "current": current_row,
            "note": "offline 扫描哈希维度；配置 BI_EMBEDDING_BACKEND=openai 后"
                    "当前后端即切换为语义向量，可直接对比两者成绩",
        }

    def export_csv(self, trace_id: str) -> tuple[str, str] | None:
        record = self.store.get(trace_id)
        if record is None:
            return None
        columns, rows = self._results.get(trace_id, ([], []))
        if not columns and record["status"] == "ok":
            fresh = self.runtime.query(record["question"])
            columns, rows = fresh["columns"], fresh["rows"]
        return f"query_{trace_id}.csv", HistoryStore.to_csv(columns, rows)

    def result_of(self, trace_id: str) -> dict | None:
        record = self.store.get(trace_id)
        if record is None:
            return None
        columns, rows = self._results.get(trace_id, ([], []))
        return {
            "record": record,
            "columns": columns,
            "rows": rows,
            "chart": recommend(columns, rows),
        }

    # ------------------------------------------------------------ 前端数据接口
    def catalog_view(self, keyword: str = "") -> dict:
        if keyword:
            return {"overview": self.catalog.overview(), "tables": self.catalog.search(keyword),
                    "documents": self.catalog.documents(), "notes": self.catalog.notes(),
                    "keyword": keyword}
        return self.catalog.as_dict()

    def audit_view(self, limit: int = 50, status: str | None = None) -> dict:
        return {
            "stats": self.audit.stats(),
            "events": [
                {**e, "reason_label": reason_label(e.get("reason", ""))}
                for e in self.audit.recent(limit, status)
            ],
        }

    def cache_view(self) -> dict:
        return {"stats": self.cache.stats(), "items": self.cache.snapshot()}

    def conversation_view(self, thread_id: str) -> dict:
        return {
            "thread_id": thread_id,
            "turns": [t.as_dict() for t in self.conversations.turns(thread_id)],
            "context": self.conversations.context(thread_id),
        }

    def benchmark_view(self, k: int = 4) -> dict:
        return sweep(self.active_db_path, self.active_notes_path, k=k)

    def retrieval_signature(self) -> str:
        """检索配置指纹：进缓存键，也进 /config，改了参数就不复用旧缓存。"""
        if self.settings.retrieval_level == "table":
            return f"table:{self.settings.table_k}:{self.settings.context_chars}"
        return f"doc:{self.settings.top_k}"

    def config_view(self) -> dict:
        return {
            "mode": self.settings.mode,
            "model": self.settings.model,
            "top_k": self.settings.top_k,
            "retrieval_level": self.settings.retrieval_level,
            "table_k": self.settings.table_k,
            "context_chars": self.settings.context_chars,
            "retrieval_signature": self.retrieval_signature(),
            "embedding_dim": self.settings.embedding_dim,
            "row_limit": self.settings.row_limit,
            "cache_ttl": self.settings.cache_ttl,
            "cache_size": self.settings.cache_size,
            "max_turns": self.settings.max_turns,
            "tables": sorted(self.runtime.allowed_tables),
            "dataset": self.active_dataset,
            "agent_mode": self.settings.agent_mode,
            "max_retries": self.settings.max_retries,
            "embedding_backend": self.settings.embedding_backend,
            "vector_backend": self.settings.vector_backend,
            "rag_backend": self.runtime.schema.backend,
            # 可观测：一眼看出「大模型 / 语义向量 / 真 Agent」当前是否真的在用
            "generator": self.runtime.generator.name,
            "llm_in_use": self.settings.mode == "live",
            # embedding_backend 是「配置写了什么」，embedding_active 是「实际生效了什么」
            "embedding_active": self.runtime.schema.backend["embedding"]["backend"],
            "embedding_in_use": (
                self.runtime.schema.backend["embedding"]["backend"] == "openai"
            ),
            "active_path": (
                "react" if self.settings.agent_mode == "react"
                and self.react.status()["available"] else "workflow"
            ),
            "react_available": self.react.status()["available"],
            # 关系从哪来：人工 / 建表语句 / 外键 / 日志 / 推断，各自几条
            "relation_sources": self.runtime.schema.relation_summary(),
            "relation_notes": list(getattr(self.runtime.schema, "relation_notes", [])),
            "relation_log_mining": self.settings.relation_log_mining,
            "relation_log_min_support": self.settings.relation_log_min_support,
        }


def stream_or_api(result: dict) -> str:
    return "stream" if result.get("_source") == "stream" else "api"
