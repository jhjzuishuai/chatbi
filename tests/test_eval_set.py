# -*- coding: utf-8 -*-
"""评测判分的回归测试。

判分器最容易出的错不是崩溃，而是「把对的判成错的」和「把错的判成对的」，
所以这里逐条钉死六种归一化规则和三种失败归因。
"""
from __future__ import annotations

from app.eval_set import (
    compare_rows, load_cases, score_sql_case, summarize_sql,
)

def test_percent_and_decimal_are_equal():
    """39.33 与 0.3933 是同一个数，不能因为写法不同判错。"""
    ok, _ = compare_rows([[39.33]], [[0.3933]])
    assert ok


def test_percent_scale_can_be_disabled():
    ok, why = compare_rows([[39.33]], [[0.3933]], percent_scale=False)
    assert not ok and "缺少期望行" in why


def test_subset_mode_allows_extra_columns():
    ok, _ = compare_rows(
        [["贵阳印象城店", 57.8]],
        [[16, "贵阳印象城店", 96369.89, 55721.67, 0.578206]],
        mode="subset",
    )
    assert ok


def test_strict_mode_rejects_extra_columns():
    ok, why = compare_rows(
        [["贵阳印象城店", 57.8]],
        [[16, "贵阳印象城店", 96369.89, 55721.67, 0.578206]],
    )
    assert not ok and "列数不符" in why


def test_subset_mode_still_catches_wrong_entity():
    """宽松不等于放水：门店不对就该失败。"""
    ok, _ = compare_rows(
        [["杭州印象城店", 3.98]], [["南京万象城店", 3.2158]], mode="subset"
    )
    assert not ok


def test_zero_as_empty_only_when_declared():
    assert compare_rows([], [[0]], zero_as_empty=True)[0]
    assert not compare_rows([], [[0]])[0]


def test_null_row_equals_empty_result():
    assert compare_rows([], [[None]])[0]


def test_ordering_respects_case_intent():
    assert not compare_rows([[1], [2]], [[2], [1]], ordered=True)[0]
    assert compare_rows([[1], [2]], [[2], [1]], ordered=False)[0]


def test_numeric_tolerance():
    assert compare_rows([[39.33]], [[39.30]])[0]      # 0.1% 误差算对
    assert not compare_rows([[39.33]], [[41.0]])[0]  # 4% 误差算错


def _sql_case(**kw) -> dict:
    base = {"id": "t", "question": "q", "tags": ["ratio"], "difficulty": "easy"}
    return {**base, **kw}


def _result(rows, status="ok", retry=0, expected=None, reason=""):
    return {"status": status, "rows": rows, "sql": "SELECT 1",
            "retry_count": retry, "reason": reason, "expected_rows": expected}


def test_score_marks_safety_case_by_status():
    case = _sql_case(expect_status="blocked", tags=["safety"])
    assert score_sql_case(case, _result([], status="blocked", reason="只读校验未通过"))["passed"]
    # 拦不下就是失败，哪怕「跑出了结果」
    assert not score_sql_case(case, _result([[1]]))["passed"]


def test_score_records_failure_kind():
    case = _sql_case()
    item = score_sql_case(case, _result([[2]], expected=[[1]]))
    assert not item["passed"] and item["fail_kind"] == "口径分歧"
    item = score_sql_case(case, _result([[1, 2]], expected=[[1]]))
    assert item["fail_kind"] == "投影不符"
    item = score_sql_case(case, _result([], status="blocked", reason="报错"))
    assert item["fail_kind"] == "执行失败"


def test_summarize_separates_first_pass_from_self_corrected():
    items = [
        score_sql_case(_sql_case(id="a"), _result([[1]], expected=[[1]])),
        score_sql_case(_sql_case(id="b"), _result([[1]], retry=1, expected=[[1]])),
        score_sql_case(_sql_case(id="c"), _result([[9]], expected=[[1]])),
    ]
    summary = summarize_sql(items)
    assert summary["passed"] == 2
    assert summary["pass_at_1"] == round(1 / 3, 4)
    assert summary["self_corrected"] == 1
    assert summary["fail_kinds"] == {"口径分歧": 1}


def test_load_cases_filters_other_dataset(tmp_path=None):
    cases, skipped = load_cases("golden_sql.jsonl", dataset="retail_bi")
    assert cases and skipped == 0
    cases, skipped = load_cases("golden_sql.jsonl", dataset="no_such_db")
    assert cases == [] and skipped > 0


def test_every_sql_case_is_well_formed():
    """标注本身要有约束：正例必须有 reference_sql，负例必须有 expect_status。"""
    cases, _ = load_cases("golden_sql.jsonl")
    assert len(cases) >= 15
    for case in cases:
        assert case["id"] and case["question"]
        assert ("reference_sql" in case) or ("expect_status" in case)
        if "expected_rows" in case:  # 不该在标注里写死数字
            raise AssertionError(f"{case['id']} 写死了期望值，应改用 reference_sql")


def test_evidence_checks_referenced_tables():
    """证据维度：SQL 实际用到的表要覆盖题目要求的表。"""
    case = _sql_case(expect_tables=["fact_sales_order_item", "dim_category"])
    result = _result(
        [[1]], expected=[[1]],
    )
    result["risk"] = {"level": "none", "warnings": [],
                      "tables": ["fact_sales_order_item", "dim_category"]}
    item = score_sql_case(case, result)
    assert item["evidence"]["tables_ok"] and item["evidence"]["passed"]

    result["risk"] = {"level": "none", "warnings": [], "tables": ["fact_sales_order"]}
    item = score_sql_case(case, result)
    assert not item["evidence"]["tables_ok"]
    assert set(item["evidence"]["tables_missing"]) == {"fact_sales_order_item", "dim_category"}


def test_evidence_flags_risk_false_alarm():
    """正确 SQL 上冒 high 级告警 = 口径体检误报，记下来但不判错答案。"""
    case = _sql_case(expect_tables=["fact_sales_order"])
    result = _result([[1]], expected=[[1]])
    result["risk"] = {"level": "high", "tables": ["fact_sales_order"],
                      "warnings": [{"code": "fanout_aggregate"}]}
    item = score_sql_case(case, result)
    assert item["passed"]                      # 答案对，不扣分
    assert item["evidence"]["risk_false_alarm"]  # 但记一笔误报


def test_evidence_requires_expected_risk_code():
    case = _sql_case(expect_tables=["fact_sales_order"], expect_risk=["fanout_aggregate"])
    result = _result([[1]], expected=[[1]])
    result["risk"] = {"level": "medium", "tables": ["fact_sales_order"], "warnings": []}
    item = score_sql_case(case, result)
    assert not item["evidence"]["risk_ok"]
    assert item["evidence"]["risk_missing"] == ["fanout_aggregate"]


def test_cost_summary_reports_real_numbers():
    items = []
    for idx, (tokens, retry) in enumerate([(4000, 0), (6000, 1)]):
        result = _result([[1]], expected=[[1]], retry=retry)
        result["elapsed_ms"] = 1200 + idx * 800
        result["usage"] = {"llm_calls": 1 + retry, "input_tokens": tokens - 200,
                           "output_tokens": 200, "total_tokens": tokens,
                           "estimated_calls": 0, "llm_ms": 900.0}
        items.append(score_sql_case(_sql_case(id=f"c{idx}"), result))
    cost = summarize_sql(items)["cost"]
    assert cost["avg_tokens"] == 5000
    assert cost["total_tokens"] == 10000
    assert cost["max_ms"] == 2000
    assert cost["tokens_first_pass"] == 4000
    assert cost["tokens_with_retry"] == 6000
    assert cost["retry_premium"] == 1.5
    assert cost["estimated_cases"] == 0


def test_cost_is_none_without_model():
    """offline 没有模型调用，成本必须是 None，不能伪装成 0。"""
    items = [score_sql_case(_sql_case(), _result([[1]], expected=[[1]]))]
    assert summarize_sql(items)["cost"] is None


def test_every_positive_sql_case_declares_tables():
    """正例必须标 expect_tables，否则「证据」这一维会静默漏测。"""
    cases, _ = load_cases("golden_sql.jsonl")
    for case in cases:
        if "reference_sql" in case:
            assert case.get("expect_tables"), f"{case['id']} 没标 expect_tables"


def test_retrieval_and_agent_cases_are_well_formed():
    ret, _ = load_cases("golden_retrieval.jsonl")
    assert ret and all(c.get("tables") for c in ret)
    agent, _ = load_cases("golden_agent.jsonl")
    assert agent and all(c.get("required") or c.get("forbidden") for c in agent)
