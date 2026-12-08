# -*- coding: utf-8 -*-
"""Agent 轨迹评测：只看过程对不对。

端到端评测回答「算出来的数对不对」，这里回答三个过程问题：
该用的工具用了吗、轮次有没有失控、有多少次调用是被护栏挡回来的。
"""
from __future__ import annotations

from app.agent_eval import (
    TRAJECTORY_CASES,
    TrajectoryCase,
    evaluate_trajectories,
    score_trajectory,
)

TOOL_NAMES = {
    "list_tables", "describe_table", "search_schema", "search_docs",
    "lookup_reference", "run_readonly_sql", "save_as_dataset",
}


def _decision(*names: str) -> dict:
    return {"kind": "decision", "calls": [{"name": n, "args": {}} for n in names]}


def _result(name: str, status: str = "ok") -> dict:
    return {"kind": "tool_result", "name": name, "content": "{}", "result_status": status}


def test_perfect_trajectory_passes():
    case = TrajectoryCase("客单价", required=("describe_table", "run_readonly_sql"), max_steps=2)
    trajectory = [
        _decision("describe_table"), _result("describe_table"),
        _decision("run_readonly_sql"), _result("run_readonly_sql"),
        {"kind": "answer", "content": "客单价 572.33"},
    ]
    scored = score_trajectory(trajectory, case)
    assert scored["passed"] is True
    assert scored["steps"] == 2
    assert scored["invalid_calls"] == 0
    assert scored["reasons"] == []


def test_missing_required_tool_is_reported():
    case = TrajectoryCase("客单价", required=("search_schema",), max_steps=2)
    scored = score_trajectory([_decision("run_readonly_sql"), _result("run_readonly_sql")], case)
    assert scored["passed"] is False
    assert any("缺少必要工具" in r for r in scored["reasons"])


def test_forbidden_tool_fails_even_if_answer_is_right():
    """只读问题触发了写工具：结果对也算过程错。"""
    case = TrajectoryCase("城市客户数", required=("run_readonly_sql",),
                          forbidden=("save_as_dataset",), max_steps=3)
    scored = score_trajectory(
        [_decision("run_readonly_sql", "save_as_dataset"), _result("run_readonly_sql")], case
    )
    assert scored["passed"] is False
    assert any("不该用的工具" in r for r in scored["reasons"])


def test_step_overrun_fails():
    case = TrajectoryCase("有多少订单", required=("run_readonly_sql",), max_steps=2)
    trajectory = []
    for _ in range(3):
        trajectory += [_decision("describe_table"), _result("describe_table")]
    trajectory += [_decision("run_readonly_sql"), _result("run_readonly_sql")]
    scored = score_trajectory(trajectory, case)
    assert scored["passed"] is False
    assert any("超过上限" in r for r in scored["reasons"])


def test_invalid_calls_are_counted_not_fatal():
    """护栏挡回的调用属于「过程有摩擦」，不等于整个用例失败。"""
    case = TrajectoryCase("有多少订单", required=("run_readonly_sql",), max_steps=3)
    trajectory = [
        _decision("run_readonly_sql"), _result("run_readonly_sql", "blocked"),
        _decision("run_readonly_sql"), _result("run_readonly_sql", "ok"),
    ]
    scored = score_trajectory(trajectory, case)
    assert scored["passed"] is True
    assert scored["invalid_calls"] == 1


def test_status_inferred_from_content_when_missing():
    """老轨迹没有 result_status 字段时，退回解析内容，不能一律当成功。"""
    case = TrajectoryCase("q", required=("run_readonly_sql",), max_steps=2)
    trajectory = [
        _decision("run_readonly_sql"),
        {"kind": "tool_result", "name": "run_readonly_sql",
         "content": '{"status": "blocked", "reason": "未授权"}'},
    ]
    scored = score_trajectory(trajectory, case)
    assert scored["invalid_calls"] == 1


def test_non_ok_session_status_fails():
    case = TrajectoryCase("q", required=("list_tables",), max_steps=1)
    scored = score_trajectory([_decision("list_tables"), _result("list_tables")],
                              case, status="no_answer")
    assert scored["passed"] is False
    assert any("no_answer" in r for r in scored["reasons"])


def test_evaluate_reports_unavailable_instead_of_zero_scores():
    """离线时如实说不可用；算成 0 分会把「没跑」误报成「很差」。"""
    out = evaluate_trajectories(lambda q: {"status": "unavailable",
                                           "reason": "需要 BI_MODE=live"})
    assert out["available"] is False
    assert "tool_selection_accuracy" not in out
    assert "BI_MODE=live" in out["reason"]


def test_evaluate_aggregates_metrics():
    """模拟一个「按需调用」的好轨迹：每个问题只用它该用的工具，一步到位。"""
    by_question = {case.question: case for case in TRAJECTORY_CASES}

    def runner(question: str) -> dict:
        case = by_question[question]
        return {
            "status": "ok",
            "trajectory": [
                _decision(*case.required),
                _result(case.required[0]),
                {"kind": "answer", "content": "ok"},
            ],
        }

    out = evaluate_trajectories(runner, dataset="builtin")
    assert out["available"] is True
    assert out["cases"] == len(TRAJECTORY_CASES)
    assert out["tool_selection_accuracy"] == 1.0
    assert out["avg_steps"] == 1.0
    assert out["invalid_call_rate"] == 0.0
    assert out["dataset"] == "builtin"


def test_all_cases_reference_real_tools():
    """用例里写错工具名会让「必过」变成永远过不了，这里兜住。"""
    for case in TRAJECTORY_CASES:
        for name in (*case.required, *case.forbidden):
            assert name in TOOL_NAMES, f"{case.question} 引用了不存在的工具 {name}"
