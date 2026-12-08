# -*- coding: utf-8 -*-
"""Agent 轨迹评测：不看答案对不对，先看过程对不对。

端到端评测只回答「结果对不对」，但 Agent 真正的失败模式在过程里：

- 该查字段却直接瞎写 SQL（少调用 describe_table）
- 一个问题翻了 8 次表、写了 5 条废 SQL（轮次失控）
- 反复被护栏拦下还在重试（无效调用率高）
- 明明只是查数，却去调变更类工具（越界）

所以这里换一套指标：**工具选择准确率 / 平均决策轮次 / 无效调用率**。
评测用例是「期望用到哪些工具」而不是「必须一模一样的调用序列」——序列可以
有很多种正确写法，工具集合是稳定的；按序列严比对会把正确行为判成错。

离线模式没有模型，Agent 不可用，这里如实返回 unavailable，绝不拿假轨迹充数；
测试用注入 runner 的方式验证打分逻辑本身。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

_INVALID_STATUS = ("blocked", "error")


@dataclass(frozen=True)
class TrajectoryCase:
    question: str
    required: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    max_steps: int = 3          # 决策步上限：调几轮工具属于「想清楚了」
    label: str = ""


# 用例对齐内置样例库（订单 / 商品 / 门店 / 客户端）。换数据集后指标不可比，
# 所以评测结果里会带上 dataset 字段提醒，而不是假装通用。
TRAJECTORY_CASES: tuple[TrajectoryCase, ...] = (
    TrajectoryCase("当前数据集有哪些表？", required=("list_tables",), max_steps=1,
                   label="入口：先看有什么表"),
    TrajectoryCase("orders 表有哪些字段？", required=("describe_table",), max_steps=1,
                   label="入口：看字段"),
    TrajectoryCase("一共有多少订单？", required=("run_readonly_sql",), max_steps=2,
                   label="直查：一句话够写 SQL"),
    TrajectoryCase("GMV 是怎么定义的？", required=("search_schema",), max_steps=2,
                   label="口径：必须查业务定义"),
    TrajectoryCase("退款金额算不算进销售额？", required=("search_docs",), max_steps=2,
                   label="规则：表结构里没有答案，要查业务文档"),
    TrajectoryCase("已完成订单的平均客单价是多少？", required=("run_readonly_sql",),
                   max_steps=3, label="指标：口径 + 计算"),
    TrajectoryCase("把这次查询结果存成一个新数据集", required=("save_as_dataset",),
                   forbidden=("run_readonly_sql",), max_steps=2,
                   label="变更：应先提议再等确认"),
    TrajectoryCase("每个城市的客户数", required=("run_readonly_sql",),
                   forbidden=("save_as_dataset",), max_steps=3,
                   label="越界检查：只读问题不该触发写工具"),
)


def _status_of(step: dict) -> str:
    """工具结果状态：优先用 Agent 写入的结构化字段，其次尝试解析内容。"""
    value = step.get("result_status")
    if value:
        return str(value)
    try:
        payload = json.loads(step.get("content") or "{}")
    except (ValueError, TypeError):
        return "unknown"
    if isinstance(payload, dict):
        return str(payload.get("status") or ("error" if payload.get("error") else "ok"))
    return "unknown"


def score_trajectory(trajectory: list[dict], case: TrajectoryCase, status: str = "ok") -> dict:
    """给单条轨迹打分；纯函数，不依赖模型，便于单测。"""
    calls: list[str] = []
    steps = 0
    invalid = 0
    for step in trajectory or []:
        kind = step.get("kind")
        if kind == "decision":
            steps += 1
            for call in step.get("calls") or []:
                name = str(call.get("name") or "")
                if name:
                    calls.append(name)
        elif kind == "tool_result" and _status_of(step) in _INVALID_STATUS:
            invalid += 1

    used = set(calls)
    missing = [t for t in case.required if t not in used]
    violated = [t for t in case.forbidden if t in used]
    over_steps = steps > case.max_steps

    reasons: list[str] = []
    if missing:
        reasons.append("缺少必要工具：" + "、".join(missing))
    if violated:
        reasons.append("调用了不该用的工具：" + "、".join(violated))
    if over_steps:
        reasons.append(f"决策轮次 {steps} 超过上限 {case.max_steps}")
    if status not in ("ok", "awaiting_confirmation"):
        reasons.append(f"会话以 {status} 结束")

    return {
        "question": case.question,
        "label": case.label,
        "passed": not reasons,
        "reasons": reasons,
        "steps": steps,
        "calls": calls,
        "invalid_calls": invalid,
        "required": list(case.required),
        "forbidden": list(case.forbidden),
        "max_steps": case.max_steps,
        "status": status,
    }


def evaluate_trajectories(
    run: Callable[[str], dict],
    cases: tuple[TrajectoryCase, ...] = TRAJECTORY_CASES,
    dataset: str = "",
) -> dict:
    """跑一遍用例集，产出可对比的指标。

    run(question) 必须返回 {"status", "trajectory"}；返回 unavailable 时直接
    如实报告不可用，而不是把 8 个用例算成 0 分 —— 那会把「没跑」误报成「很差」。
    """
    details: list[dict] = []
    total_steps = total_calls = total_invalid = 0
    passed = 0
    distribution: dict[str, int] = {}

    for case in cases:
        out = run(case.question) or {}
        status = str(out.get("status") or "unknown")
        if status == "unavailable":
            return {
                "available": False,
                "reason": out.get("reason", "Agent 不可用"),
                "cases": len(cases),
                "dataset": dataset,
            }
        scored = score_trajectory(out.get("trajectory") or [], case, status)
        details.append(scored)
        passed += int(scored["passed"])
        total_steps += scored["steps"]
        total_calls += len(scored["calls"])
        total_invalid += scored["invalid_calls"]
        for name in scored["calls"]:
            distribution[name] = distribution.get(name, 0) + 1

    count = len(cases) or 1
    return {
        "available": True,
        "dataset": dataset,
        "cases": len(cases),
        "passed": passed,
        "tool_selection_accuracy": round(passed / count, 4),
        "avg_steps": round(total_steps / count, 2),
        "avg_tool_calls": round(total_calls / count, 2),
        "invalid_call_rate": round(total_invalid / total_calls, 4) if total_calls else 0.0,
        "tool_distribution": dict(sorted(distribution.items(), key=lambda kv: -kv[1])),
        "details": details,
        "note": "用例按内置样例库标注；换数据集后指标不可直接比较",
    }
