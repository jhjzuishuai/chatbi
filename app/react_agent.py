# -*- coding: utf-8 -*-
"""ReAct Agent：bind_tools + ToolNode 循环，让模型自主决定调用哪个工具、调用几次。

与主工作流（graph.py 的 Text2SQL DAG）是两条并列路径：
- workflow：确定性五节点 + 自纠错回环，offline 可跑、可回归测试
- react   ：模型自主规划（list_tables -> describe_table -> run_readonly_sql），
            需要 BI_MODE=live 接真模型；offline 明确返回 unavailable，不伪造轨迹

两者共用同一套 schema RAG、SQL 安全闸门与只读连接。

图结构（v2，加了确认闸门）：

    START -> agent --(有 tool_calls)--> gate --(放行)--> tools --> agent
                    \\--(无 tool_calls)--> END      \\--(拒绝/拦截)--> agent

gate 是新增的一层：只读调用直接放行，变更类调用会 `interrupt()` 暂停，
把「要做什么、影响什么、能不能退」摆给用户，等人点了确认才继续。
为什么不用提示词让模型自己问一句「要保存吗」：模型可以忘、可以被上下文带偏，
而 `interrupt` 是图层面的暂停，不依赖模型记性。
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import Command, interrupt

from . import observability
from .config import Settings
from .graph import BIRuntime
from .hitl import (
    APPROVED,
    DENIED,
    ApprovalStore,
    describe,
    needs_confirmation,
    validate_write,
)
from .tools import build_tools

_SYSTEM = """你是数据分析 Agent。可以调用工具自主完成分析。

当前激活的数据集：{dataset}
当前数据集可用的表：{tables}

工作建议：
- 先用 list_tables 了解有哪些表，必要时 describe_table 看字段与行数；
- 涉及指标口径时用 search_schema 查业务定义（口径文档随当前数据集变化）；
- 问题里出现的具体名称（物料、商品、品类、客户、城市等）通常是某个文本字段的取值，
  search_schema 会返回「字段取值」段落；命中后用 WHERE 字段 LIKE '%名称%' 过滤；
- 问的是「规则 / 口径差别 / 为什么和财务对不上」而不是「有哪些字段」时，
  用 search_docs 查业务规则文档，不要拿表结构硬凑答案；
- 涉及汇率、单位换算、节假日这类系统外数据时用 lookup_reference，
  它返回 not_found 就如实说不确定，不要自己编一个数；
- 用户明确要求「保存 / 存成数据集 / 导出成新表」时才调用 save_as_dataset。
  它只登记提案，系统会暂停等用户确认；调用后立刻停止，不要重复调用，
  也不要用 run_readonly_sql 绕过它去执行；
- 用 run_readonly_sql 执行只读 SELECT 拿数据，工具会自动做安全校验；
- 如果工具返回 blocked / error，阅读原因并换一条 SQL 重试，最多重试 3 次；
- 拿到结果后用中文简洁回答，说明用了哪些表、关键数字是多少。

约束：
- 只能查询，不能修改数据；不要编造没查到的数字。
- 只有表名、字段名和字段取值都对应不上问题时（例如库里没有任何订单相关表却问订单数），
  才说明「当前数据集不含相关数据，请切换数据集」，不要编造 SQL，
  也不要把别的业务口径硬套到现有表上。
- 问题要求的度量在字段里不存在时（如问「质量最好」但只有单价），
  先照实说明缺哪个字段，再用最接近的数值字段给出参考结果，不要直接判为无数据。"""


def build_system_prompt(runtime, memory_text: str = "") -> str:
    """拼系统提示词。抽成纯函数，离线也能断言「记忆有没有真的进提示词」。

    记忆按 thread 变化，所以不能在建图时固化一次；每次调用模型时现拼。
    """
    base = _SYSTEM.format(
        dataset=runtime.namespace,
        tables=", ".join(sorted(runtime.allowed_tables)) or "（无）",
    )
    text = (memory_text or "").strip()
    return f"{base}\n\n{text}" if text else base


class ReactBIAgent:
    """对外暴露 status() / chat(question, thread_id) / resume(thread_id, approved)。"""

    def __init__(
        self,
        settings: Settings,
        runtime: BIRuntime,
        memory=None,
        approvals: ApprovalStore | None = None,
        on_approve=None,
    ) -> None:
        self.settings = settings
        self.runtime = runtime
        self.memory = memory
        self.approvals = approvals
        self.on_approve = on_approve
        self.tools = build_tools(runtime)
        self.tool_names = [t.name for t in self.tools]
        self._graph = None
        self._reason = ""
        self._system = build_system_prompt(runtime)
        if settings.mode == "live":
            try:
                self._graph = self._build()
            except Exception as exc:  # 缺 Key / 依赖时不要拖垮整个服务
                self._reason = f"{type(exc).__name__}: {exc}"
        else:
            self._reason = (
                "ReAct Agent 需要 BI_MODE=live 与可用的 OpenAI 兼容端点；"
                "当前 offline 模式请使用 /query（带自纠错回环的工作流）"
            )

    # ------------------------------------------------------------ 组图
    def _build(self):
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = {"model": self.settings.model, "temperature": 0}
        if self.settings.base_url:
            kwargs["base_url"] = self.settings.base_url
        if self.settings.api_key:
            kwargs["api_key"] = self.settings.api_key
        llm = ChatOpenAI(**kwargs).bind_tools(self.tools)

        def call_model(state: MessagesState, config: RunnableConfig) -> dict:
            # 记忆按 thread 取，不能在建图时固化：同一张图服务所有会话
            tid = ((config or {}).get("configurable") or {}).get("thread_id", "")
            memory_text = self.memory.render(tid) if self.memory else ""
            system = build_system_prompt(self.runtime, memory_text)
            messages = [SystemMessage(content=system)] + list(state["messages"])
            return {"messages": [llm.invoke(messages)]}

        def route(state: MessagesState) -> str:
            last = state["messages"][-1]
            return "gate" if getattr(last, "tool_calls", None) else END

        def gate(state: MessagesState, config: RunnableConfig) -> dict:
            """确认闸门：只读放行；变更类暂停等人；不合法直接返回拦截结果。"""
            last = state["messages"][-1]
            calls = getattr(last, "tool_calls", None) or []
            # 直接传原始 call 对象：后面要靠 identity 区分「批准的那个」和「同批其他」
            risky = needs_confirmation(calls, enabled=bool(self.settings.hitl_enabled))
            if not risky:
                return {}

            target = risky[0]
            args = dict(target.get("args") or {})
            ok, why, normalized = validate_write(args, self.runtime)
            if not ok:
                return {"messages": [_tool_message(target, {"status": "blocked", "reason": why})]}

            tid = ((config or {}).get("configurable") or {}).get("thread_id", "")
            store = self.approvals
            if store is None:
                return {"messages": [_tool_message(
                    target, {"status": "blocked", "reason": "未配置确认通道，禁止写入"}
                )]}
            proposal = store.create(tid, str(target.get("name") or ""), {**args, "sql": normalized})

            # 暂停点：恢复时本节点会从头重跑，所以上面的 create 必须幂等
            decision = interrupt({"type": "confirm_write", "proposal": describe(proposal)})
            approved = bool((decision or {}).get("approved"))

            if not approved:
                store.resolve(proposal.id, DENIED)
                return {"messages": [
                    _tool_message(c, {
                        "status": "denied",
                        "reason": "用户拒绝了该操作，未写入任何数据。不要重试，直接说明已取消。",
                    })
                    for c in calls
                ]}

            result = (
                self.on_approve(proposal)
                if self.on_approve
                else {"status": "error", "reason": "未配置执行器"}
            )
            store.resolve(proposal.id, APPROVED, result)
            messages = [_tool_message(target, result)]
            # 同批的其他调用一律不执行：一次确认只授权一个动作，避免「点一次同意，写了三张表」
            for other in calls:
                if other is not target:
                    messages.append(_tool_message(other, {
                        "status": "skipped",
                        "reason": "与需确认的操作同批提交，已跳过；需要时请重新发起",
                    }))
            return {"messages": messages}

        def after_gate(state: MessagesState) -> str:
            # gate 返回 ToolMessage 表示「已经给了结果」，直接回到模型；否则交给 ToolNode
            return "agent" if isinstance(state["messages"][-1], ToolMessage) else "tools"

        builder = StateGraph(MessagesState)
        builder.add_node("agent", call_model)
        builder.add_node("gate", gate)
        builder.add_node("tools", ToolNode(self.tools))
        builder.add_edge(START, "agent")
        builder.add_conditional_edges("agent", route, {"gate": "gate", END: END})
        builder.add_conditional_edges("gate", after_gate, {"agent": "agent", "tools": "tools"})
        builder.add_edge("tools", "agent")     # 工具结果回灌，模型继续决策
        return builder.compile(checkpointer=MemorySaver())

    # ------------------------------------------------------------ 状态
    def status(self) -> dict:
        return {
            "available": self._graph is not None,
            "mode": self.settings.mode,
            "agent_mode": self.settings.agent_mode,
            "model": self.settings.model,
            "tools": self.tool_names,
            "max_retries": self.settings.max_retries,
            "hitl": bool(self.settings.hitl_enabled),
            "pending_approvals": len(self.approvals.pending()) if self.approvals else 0,
            "reason": self._reason or "ready",
        }

    # ------------------------------------------------------------ 运行
    def chat(self, question: str, thread_id: str = "default") -> dict:
        if self._graph is None:
            return {
                "status": "unavailable",
                "answer": "",
                "trajectory": [],
                "reason": self._reason,
                "tools": self.tool_names,
            }
        import uuid

        tid = thread_id or uuid.uuid4().hex[:10]
        with observability.span(
            "bi.react", run_type="chain",
            inputs={"question": question, "thread_id": tid},
        ) as rec:
            result = self._graph.invoke(
                {"messages": [HumanMessage(content=str(question or "").strip())]},
                config={"configurable": {"thread_id": tid}, "recursion_limit": 30},
            )
            out = self._finish(result, tid, question)
            rec.log(
                status=out.get("status"),
                tools=out.get("tools_used"),
                sql=(out.get("sql_result") or {}).get("sql"),
                answer=out.get("answer"),
            )
            return observability.attach(out, rec)

    def resume(self, thread_id: str, approved: bool) -> dict:
        """恢复被 confirm_write 暂停的会话。"""
        if self._graph is None:
            return {
                "status": "unavailable", "answer": "", "trajectory": [],
                "reason": self._reason, "tools": self.tool_names,
            }
        result = self._graph.invoke(
            Command(resume={"approved": bool(approved)}),
            config={"configurable": {"thread_id": thread_id}, "recursion_limit": 30},
        )
        return self._finish(result, thread_id, "")

    # ------------------------------------------------------------ 结果整理
    def _finish(self, result: dict, tid: str, question: str) -> dict:
        pending = _interrupt_payload(result)
        if pending is not None:
            return {
                "status": "awaiting_confirmation",
                "answer": "",
                "trajectory": self._trajectory(result.get("messages", [])),
                "sql_result": None,
                "tools_used": [],
                "thread_id": tid,
                "tools": self.tool_names,
                "confirmation": pending,
            }

        messages = result.get("messages", [])
        trajectory = self._trajectory(messages)
        tools_used = [
            call.get("name", "")
            for step in trajectory if step["kind"] == "decision"
            for call in step.get("calls", [])
        ]
        # 轨迹里的 content 会被截到 800 字用于展示，但结果提取必须用完整数据：
        # 之前 /query 直接 json.loads(截断后的 content) 必然失败，于是 rows 永远是空，
        # 而 answer 里却有数据 —— 表格空着、回答却列了 5 条，自相矛盾。
        last_sql_result: dict | None = None
        for step in trajectory:
            if step["kind"] == "tool_result" and step.get("name") == "run_readonly_sql":
                payload = step.get("_payload")
                if isinstance(payload, dict) and payload.get("status") == "ok":
                    last_sql_result = payload
        for step in trajectory:
            step.pop("_payload", None)

        answer = ""
        for msg in reversed(messages):
            if isinstance(msg, AIMessage) and msg.content and not getattr(msg, "tool_calls", None):
                answer = str(msg.content)
                break
        return {
            "status": "ok" if answer else "no_answer",
            "answer": answer,
            "trajectory": trajectory,
            "sql_result": last_sql_result,
            "tools_used": [t for t in tools_used if t],
            "thread_id": tid,
            "question": question,
            "tools": self.tool_names,
        }

    @staticmethod
    def _trajectory(messages: list) -> list[dict]:
        """把消息流压成前端可读、评测可算的轨迹。

        tool_result 额外带一个 `result_status`：截断后的文本不一定能解析成 JSON，
        但「这次调用是 ok 还是 blocked」在截断前就能确定，必须在这里提取，
        否则轨迹评测只能靠猜。
        """
        trajectory: list[dict] = []
        for i, msg in enumerate(messages):
            if isinstance(msg, AIMessage):
                calls = getattr(msg, "tool_calls", None) or []
                if calls:
                    trajectory.append({
                        "step": i, "kind": "decision",
                        "calls": [{"name": c.get("name"), "args": c.get("args")}
                                  for c in calls],
                    })
                elif msg.content:
                    trajectory.append({"step": i, "kind": "answer",
                                       "content": str(msg.content)[:800]})
            elif isinstance(msg, ToolMessage):
                raw = str(msg.content)
                payload = _parse(raw)
                entry = {
                    "step": i, "kind": "tool_result",
                    "name": getattr(msg, "name", ""),
                    "content": raw[:800],
                    "result_status": _result_status(payload),
                }
                if payload is not None:
                    entry["_payload"] = payload
                trajectory.append(entry)
        return trajectory


def _parse(raw: str) -> dict | None:
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _result_status(payload: dict | None) -> str:
    if payload is None:
        return "unknown"
    if payload.get("error") and not payload.get("status"):
        return "error"
    return str(payload.get("status") or "ok")


def _tool_message(call: dict, payload: dict) -> ToolMessage:
    return ToolMessage(
        content=json.dumps(payload, ensure_ascii=False, default=str),
        tool_call_id=str(call.get("id") or ""),
        name=str(call.get("name") or ""),
    )


def _interrupt_payload(result: dict) -> dict | None:
    """从 invoke 结果里取暂停信息；没暂停就返回 None。"""
    interrupts = result.get("__interrupt__")
    if not interrupts:
        return None
    first = interrupts[0]
    value = getattr(first, "value", None)
    if value is None and isinstance(first, dict):
        value = first.get("value")
    return value if isinstance(value, dict) else {"type": "confirm_write"}
