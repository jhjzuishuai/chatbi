# -*- coding: utf-8 -*-
"""节点级流式：把一次 LangGraph 执行拆成 SSE 事件，前端能实时看到走到哪一步。

用 graph.stream(stream_mode="updates") 拿到每个节点的 state 增量，
不额外调用模型、不重跑图；最终事件携带与 /query 完全一致的结果结构。
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterator

from .graph import BIRuntime

NODE_INFO: dict[str, dict[str, str]] = {
    "retrieve_schema": {"title": "Schema 检索", "desc": "按问题召回相关表结构与业务口径"},
    "generate_sql": {"title": "生成 SQL", "desc": "结合上下文生成只读 SELECT"},
    "validate": {"title": "安全校验", "desc": "白名单 / 黑名单 / EXPLAIN 预检"},
    "revise": {"title": "Agent 自纠", "desc": "把错误原因回灌模型，重写 SQL 后重新校验"},
    "execute": {"title": "只读执行", "desc": "以 mode=ro 连接执行并返回结果集"},
    "reject": {"title": "拦截终止", "desc": "校验未通过，不进入执行节点"},
    "summarize": {"title": "汇总答案", "desc": "生成自然语言回答并标注引用表"},
}

_INITIAL: dict[str, Any] = {
    "question": "", "schema_docs": [], "sql": "", "valid": False, "reason": "",
    "columns": [], "rows": [], "answer": "", "tables": [], "steps": [],
    "retry_count": 0, "attempts": [], "corrections": [],
}


def state_to_result(state: dict, runtime: BIRuntime) -> dict:
    """复用 BIRuntime.result_from_state()，保证 /query 与 SSE 结果结构一致。"""
    out = runtime.result_from_state(state)
    out["schema_docs"] = state.get("schema_docs", [])
    return out


def iter_events(runtime: BIRuntime, question: str) -> Iterator[dict]:
    """产出事件字典；不依赖 HTTP，可直接单测。"""
    initial = {**_INITIAL, "question": str(question or "").strip()}
    state: dict[str, Any] = dict(initial)
    started = time.perf_counter()
    yield {"event": "start", "question": initial["question"], "at": round(time.perf_counter(), 3)}

    for update in runtime.graph.stream(
        initial, stream_mode="updates", config={"recursion_limit": 25}
    ):
        for node, partial in update.items():
            state.update(partial)
            info = NODE_INFO.get(node, {"title": node, "desc": ""})
            detail: dict[str, Any] = {"steps": list(state.get("steps", []))}
            if node == "retrieve_schema":
                detail["tables"] = list(state.get("tables", []))
                detail["documents"] = len(state.get("schema_docs", []))
            elif node == "generate_sql":
                detail["sql"] = state.get("sql", "")
            elif node == "validate":
                detail["valid"] = bool(state.get("valid"))
                detail["reason"] = state.get("reason", "")
            elif node == "revise":
                attempts = state.get("attempts", [])
                detail["round"] = state.get("retry_count", 0)
                detail["reason"] = attempts[-1]["reason"] if attempts else ""
                detail["revised_to"] = state.get("sql", "")
            elif node == "execute":
                detail["columns"] = state.get("columns", [])
                detail["row_count"] = len(state.get("rows", []))
            elif node == "reject":
                detail["reason"] = state.get("reason", "")
            elif node == "summarize":
                detail["answer"] = state.get("answer", "")
            yield {
                "event": "node",
                "node": node,
                "title": info["title"],
                "desc": info["desc"],
                "detail": detail,
                "at": round(time.perf_counter(), 3),
            }

    result = state_to_result(state, runtime)
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    yield {"event": "done", "result": result, "at": round(time.perf_counter(), 3)}


def sse(event: dict) -> str:
    """格式化为 SSE 帧。json.dumps 保证中文不乱码、换行不破坏帧结构。"""
    return "data: " + json.dumps(event, ensure_ascii=False, default=str) + "\n\n"


def collect(runtime: BIRuntime, question: str) -> tuple[list[dict], dict]:
    """测试用：一次性拿到所有事件与最终结果。"""
    events = list(iter_events(runtime, question))
    return events, events[-1]["result"]
