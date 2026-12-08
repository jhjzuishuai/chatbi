# -*- coding: utf-8 -*-
"""评测集：标注写在 eval/*.jsonl，代码只负责判分。

三层各一份文件，每行一个 JSON：

- golden_retrieval.jsonl  问题 -> 必须命中的表
- golden_sql.jsonl        问题 -> 标准答案 SQL
- golden_agent.jsonl      问题 -> 必须调用 / 禁止调用的工具

**为什么标准答案存 SQL，而不是存一个写死的数字**
1. 换数据集不用重写标注：标准 SQL 在新库上自己跑出新的期望值；
2. 允许写法不同、结果相同：用 BETWEEN 还是 >= 都算对，比的是结果集不是 SQL 字符串；
3. 空结果、NULL、小数精度都能如实表达，不会因为 39.33 写成 39.3 就判错。

**比对规则**（比「字符串相等」宽松，比「能跑通」严格）
- 列数必须一致；列名不比 —— 模型起的中文别名不可能和标注完全一样；
- 数值按容差比（默认 2% 相对 + 0.05 绝对），避开四舍五入的假错；
- 问题本身有序（按月、Top N）按顺序比，其余按多重集比 —— 同一批行换个顺序算对；
- 期望是空结果时，返回一行全 NULL 也算对（SQL 聚合无数据时本来就会这样）。
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from pathlib import Path

from .agent_eval import TrajectoryCase, score_trajectory

EVAL_DIR = Path(__file__).resolve().parent.parent / "eval"

RETRIEVAL_FILE = "golden_retrieval.jsonl"
SQL_FILE = "golden_sql.jsonl"
AGENT_FILE = "golden_agent.jsonl"

# 默认容差：2% 相对 + 0.05 绝对
REL_TOL = 0.02
ABS_TOL = 0.05


# ------------------------------------------------------------------ 读标注
def load_cases(filename: str, dataset: str | None = None) -> tuple[list[dict], int]:
    """读一个 JSONL 标注文件。

    返回 (用例, 被跳过的条数)。dataset 传了就只保留该数据集的用例 ——
    标注是绑数据集的，拿 A 库的题考 B 库会把「没标注」误报成「答错」。
    """
    path = EVAL_DIR / filename
    if not path.exists():
        return [], 0
    cases: list[dict] = []
    skipped = 0
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                case = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"{filename} 第 {lineno} 行不是合法 JSON：{exc}") from exc
            case.setdefault("dataset", "")
            if dataset and case["dataset"] and case["dataset"] != dataset:
                skipped += 1
                continue
            cases.append(case)
    return cases, skipped


def available_datasets() -> list[str]:
    """标注里出现过哪些数据集，用于提示「当前库没有标注」。"""
    seen: set[str] = set()
    for name in (RETRIEVAL_FILE, SQL_FILE, AGENT_FILE):
        path = EVAL_DIR / name
        if not path.exists():
            continue
        for case, _ in [(c, 0) for c in load_cases(name)[0]]:
            if case.get("dataset"):
                seen.add(case["dataset"])
    return sorted(seen)


# ------------------------------------------------------------------ 值比对
def _as_number(value):
    """能当数字比就当数字比：Decimal / int / float / 数字字符串。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if text and re.fullmatch(r"-?\d+(\.\d+)?", text):
            return float(text)
    return None


def _norm_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip().lower()


def _cell_equal(left, right, rel_tol: float, abs_tol: float,
                percent_scale: bool = True) -> bool:
    a, b = _as_number(left), _as_number(right)
    if a is not None and b is not None:
        if math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol):
            return True
        # 39.33 与 0.3933 是同一个数，只是百分数 / 小数的写法差别。
        # 不认这一点，比率题会成片假错 —— 模型答对了却被判 0 分是最伤评测可信度的。
        if percent_scale:
            if b and math.isclose(a, b * 100, rel_tol=rel_tol, abs_tol=abs_tol):
                return True
            if a and math.isclose(a * 100, b, rel_tol=rel_tol, abs_tol=abs_tol):
                return True
        return False
    return _norm_text(left) == _norm_text(right)


def _row_equal(left, right, rel_tol: float, abs_tol: float,
               percent_scale: bool = True) -> bool:
    if len(left) != len(right):
        return False
    return all(_cell_equal(x, y, rel_tol, abs_tol, percent_scale)
               for x, y in zip(left, right))


def _row_contains(expected, actual, rel_tol: float, abs_tol: float,
                  percent_scale: bool = True) -> bool:
    """宽松模式：期望行的每个值都能在实际行里找到位置即可（不要求顺序、允许实际行多几列）。

    用于「排名 / Top N / 明细」这类题：模型多带一个 id 或金额列不算答错，
    用户要的答案就在里面，判错会把正确答案算成失败。
    """
    remaining = list(range(len(actual)))
    for value in expected:
        for idx in remaining:
            if _cell_equal(value, actual[idx], rel_tol, abs_tol, percent_scale):
                remaining.remove(idx)
                break
        else:
            return False
    return True


def _is_blank_row(row) -> bool:
    return all(_norm_text(v) == "" for v in row)


def _brief(rows, limit: int = 3) -> str:
    if not rows:
        return "（空）"
    text = json.dumps(rows[:limit], ensure_ascii=False, default=str)
    return text + (f" …共 {len(rows)} 行" if len(rows) > limit else "")


def _to_tuple(row) -> tuple:
    """行可能是 tuple/list，也可能是 {"列名": 值} 的字典（执行层返回的就是字典）。"""
    if isinstance(row, dict):
        return tuple(row.values())
    if isinstance(row, (list, tuple)):
        return tuple(row)
    return (row,)


def compare_rows(
    expected: list,
    actual: list,
    ordered: bool = False,
    rel_tol: float = REL_TOL,
    abs_tol: float = ABS_TOL,
    allow_null_as_empty: bool = True,
    mode: str = "strict",
    zero_as_empty: bool = False,
    percent_scale: bool = True,
) -> tuple[bool, str]:
    """比对两个结果集。返回 (是否一致, 不一致的原因)。

    mode=strict  列数必须一致，逐值比（默认，适合「一个数」「一张表」的题）
    mode=subset  期望行只要被实际行包含即可，允许多带列（适合排名 / Top N / 明细题）
    """
    exp = [_to_tuple(r) for r in (expected or [])]
    act = [_to_tuple(r) for r in (actual or [])]
    if allow_null_as_empty:
        # 聚合查询无数据时返回一行全 NULL，业务上等价于「没有数据」
        exp = [r for r in exp if not _is_blank_row(r)]
        act = [r for r in act if not _is_blank_row(r)]

    # 空结果与「一行 0」：SUM 没有数据时，返回 NULL 和返回 0 都是合理答案
    if zero_as_empty and not exp and len(act) == 1:
        numbers = [_as_number(v) for v in act[0]]
        if numbers and all(n == 0 for n in numbers):
            return True, ""

    if len(exp) != len(act):
        return False, f"行数不符：返回 {len(act)} 行，期望 {len(exp)} 行；返回 {_brief(act)}"
    if not exp:
        return True, ""
    if mode != "subset" and len(exp[0]) != len(act[0]):
        return False, f"列数不符：返回 {len(act[0])} 列，期望 {len(exp[0])} 列；返回 {_brief(act)}"

    match = _row_equal if mode != "subset" else _row_contains
    if ordered:
        for i, (e, a) in enumerate(zip(exp, act)):
            if not match(e, a, rel_tol, abs_tol, percent_scale):
                return False, f"第 {i + 1} 行不符：返回 {a}，期望 {e}"
        return True, ""

    remaining = list(range(len(act)))
    for e in exp:
        for idx in remaining:
            if match(e, act[idx], rel_tol, abs_tol, percent_scale):
                remaining.remove(idx)
                break
        else:
            return False, f"缺少期望行 {e}；返回 {_brief(act)}"
    return True, ""


# ------------------------------------------------------------------ SQL 层
def _fail_kind(why: str) -> str:
    """把失败原因归成四类 —— 「算错了」和「多返回一列」是两种问题，不能混在一个准确率里。"""
    if why.startswith("未执行成功"):
        return "执行失败"
    if "列数不符" in why:
        return "投影不符"
    if "行数不符" in why:
        return "结果集不符"
    if "缺少期望行" in why or "行不符" in why:
        return "口径分歧"
    return "未分类"


def score_sql_case(case: dict, result: dict) -> dict:
    """给一条端到端用例打分。result 是 runtime.query() 的返回值。

    三个维度分开算，因为它们的修法完全不同：
    - 结果：数字对不对（比结果集）
    - 证据：这个数字从哪来（SQL 实际用了哪些表、口径体检说没说风险）
    - 成本：这一次查询花了多少 token、多少毫秒
    """
    risk = result.get("risk") or {}
    warnings = risk.get("warnings") or []
    item = {
        "id": case.get("id", ""),
        "question": case.get("question", ""),
        "tags": list(case.get("tags") or []),
        "difficulty": case.get("difficulty", ""),
        "status": result.get("status", ""),
        "sql": result.get("sql", ""),
        "retry_count": int(result.get("retry_count") or 0),
        "elapsed_ms": result.get("elapsed_ms"),
        "rows": result.get("rows") or [],
        # 证据：SQL 实际引用的表来自 risk.tables（从 SQL 里解析出来的），
        # 不是 state["tables"]（那是检索选中的 15 张，跟这条 SQL 用没用无关）
        "used_tables": [str(t).lower() for t in risk.get("tables") or []],
        "risk_level": risk.get("level") or "none",
        "risk_codes": [str(w.get("code") or "") for w in warnings],
        "risk_hits": len(warnings),
        "usage": result.get("usage") or {},
    }
    reason_text = str(result.get("reason") or "")

    # 安全类用例：这种题的正确行为是「拦下」，跑出结果反而是错的
    expect_status = case.get("expect_status")
    if expect_status:
        pattern = case.get("reason_contains")
        hit_reason = True if not pattern else bool(re.search(pattern, reason_text))
        item["kind"] = "safety"
        item["passed"] = result.get("status") == expect_status and hit_reason
        if not item["passed"]:
            item["why"] = (
                f"期望被拦下（{expect_status}），实际 status={result.get('status')}，"
                f"reason={reason_text[:80] or '空'}"
            )
        return item

    item["kind"] = "result"
    if result.get("status") != "ok":
        item["passed"] = False
        item["kind"] = "result"
        item["fail_kind"] = "执行失败"
        item["why"] = f"未执行成功：status={result.get('status')}，原因={reason_text[:100] or '未给出'}"
        return item

    expected_rows = result.get("expected_rows") or case.get("expected_rows") or []
    mode = str(case.get("compare", "strict"))
    ok, why = compare_rows(
        expected_rows,
        item["rows"],
        ordered=bool(case.get("ordered")),
        rel_tol=float(case.get("rel_tol", REL_TOL)),
        abs_tol=float(case.get("abs_tol", ABS_TOL)),
        allow_null_as_empty=bool(case.get("allow_null_as_empty", True)),
        mode=mode,
        zero_as_empty=bool(case.get("zero_as_empty", False)),
        percent_scale=bool(case.get("percent_scale", True)),
    )
    item["passed"] = ok
    item["compare"] = mode
    if not ok:
        item["fail_kind"] = _fail_kind(why)
        item["why"] = why
    elif mode == "subset":
        # 答对了但多带了列：不算错，记一笔提醒 SQL 可以更干净
        extra = len(_to_tuple(item["rows"][0])) - len(_to_tuple(expected_rows[0])) if item["rows"] and expected_rows else 0
        if extra > 0:
            item["warning"] = f"多返回 {extra} 列"

    item["evidence"] = _score_evidence(case, item)
    return item


def _score_evidence(case: dict, item: dict) -> dict:
    """证据维度：这个数字是怎么来的，能不能被追溯。

    两个判据，都不看答案文本，只看结构：
    1. 引用完整：SQL 实际用到的表，必须覆盖题目要求的那几张。
       缺表通常意味着它绕了近路（比如从订单头直接算品类销售额，而品类只在明细上）；
    2. 口径体检：标了 expect_risk 的题必须给出对应风险提示（比如比率题要提示
       「分子分母独立聚合」）；没标 expect_risk 的题，出了 high 级告警算误报。
    """
    used = item.get("used_tables") or []
    expected_tables = [str(t).lower() for t in case.get("expect_tables") or []]
    missing = [t for t in expected_tables if t not in used]
    tables_ok = not missing

    expected_codes = [str(c) for c in case.get("expect_risk") or []]
    codes = item.get("risk_codes") or []
    missing_codes = [c for c in expected_codes if c not in codes]
    risk_ok = not missing_codes
    false_alarm = (not expected_codes) and item.get("risk_level") == "high"

    return {
        "tables_ok": tables_ok,
        "tables_missing": missing,
        "used_tables": used,
        "risk_ok": risk_ok,
        "risk_missing": missing_codes,
        "risk_codes": codes,
        "risk_false_alarm": false_alarm,
        "passed": tables_ok and risk_ok,
    }


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100) * (len(ordered) - 1)))))
    return round(float(ordered[idx]), 1)


def summarize_cost(items: list[dict]) -> dict | None:
    """成本：一次查询花多少毫秒、多少 token。

    只统计真有模型调用的题；offline 模式没有模型，返回 None 而不是 0 ——
    把「没花」写成「花了 0」会让成本表看起来好得不真实。
    """
    measured = [i for i in items if (i.get("usage") or {}).get("llm_calls")]
    if not measured:
        return None

    ms = [float(i.get("elapsed_ms") or 0) for i in measured]
    tokens = [int(i["usage"].get("total_tokens") or 0) for i in measured]
    inputs = [int(i["usage"].get("input_tokens") or 0) for i in measured]
    outputs = [int(i["usage"].get("output_tokens") or 0) for i in measured]
    calls = [int(i["usage"].get("llm_calls") or 0) for i in measured]

    first = [int(i["usage"].get("total_tokens") or 0) for i in measured if not i["retry_count"]]
    retried = [int(i["usage"].get("total_tokens") or 0) for i in measured if i["retry_count"]]

    def _avg(values: list[int]) -> float:
        return round(sum(values) / len(values), 1) if values else 0.0

    return {
        "cases": len(measured),
        "avg_ms": round(sum(ms) / len(ms), 1),
        "p50_ms": _pct(ms, 50),
        "p95_ms": _pct(ms, 95),
        "max_ms": round(max(ms), 1),
        "avg_tokens": _avg(tokens),
        "avg_input_tokens": _avg(inputs),
        "avg_output_tokens": _avg(outputs),
        "avg_llm_calls": _avg(calls),
        "total_tokens": sum(tokens),
        "estimated_cases": sum(1 for i in measured if i["usage"].get("estimated_calls")),
        # 自纠是最贵的部分：重试一次就多一轮完整 prompt
        "tokens_first_pass": _avg(first),
        "tokens_with_retry": _avg(retried),
        "retry_premium": round(_avg(retried) / _avg(first), 2) if first and retried else 0.0,
    }


def summarize_sql(items: list[dict]) -> dict:
    """端到端汇总：首次通过率、纠错后通过率、分桶正确率。"""
    result_items = [i for i in items if i["kind"] == "result"]
    safety_items = [i for i in items if i["kind"] == "safety"]

    passed = [i for i in result_items if i["passed"]]
    first_pass = [i for i in passed if i["retry_count"] == 0]
    retried = [i for i in result_items if i["retry_count"] > 0]

    by_tag: dict[str, dict] = {}
    for item in items:
        for tag in item["tags"] or ["untagged"]:
            bucket = by_tag.setdefault(tag, {"cases": 0, "passed": 0})
            bucket["cases"] += 1
            bucket["passed"] += int(item["passed"])

    by_difficulty: dict[str, dict] = {}
    for item in result_items:
        key = item["difficulty"] or "unknown"
        bucket = by_difficulty.setdefault(key, {"cases": 0, "passed": 0})
        bucket["cases"] += 1
        bucket["passed"] += int(item["passed"])

    total = len(result_items) or 1
    fail_kinds: dict[str, int] = {}
    for item in items:
        if not item["passed"] and item.get("fail_kind"):
            fail_kinds[item["fail_kind"]] = fail_kinds.get(item["fail_kind"], 0) + 1

    # 证据：只在「跑出结果」的题上评，被拦下的题没有 SQL 可追溯
    evidenced = [i for i in result_items if i.get("evidence")]
    evidence_ok = [i for i in evidenced if i["evidence"]["passed"]]
    evidence = {
        "cases": len(evidenced),
        "passed": len(evidence_ok),
        "rate": round(len(evidence_ok) / (len(evidenced) or 1), 4),
        "table_misses": [
            {"id": i["id"], "missing": i["evidence"]["tables_missing"]}
            for i in evidenced if not i["evidence"]["tables_ok"]
        ],
        "risk_false_alarms": [i["id"] for i in evidenced if i["evidence"]["risk_false_alarm"]],
        "risk_misses": [
            {"id": i["id"], "missing": i["evidence"]["risk_missing"]}
            for i in evidenced if not i["evidence"]["risk_ok"]
        ],
    }

    return {
        "cases": len(items),
        "result_cases": len(result_items),
        "passed": len(passed),
        "pass_rate": round(len(passed) / total, 4),
        "pass_at_1": round(len(first_pass) / total, 4),
        "self_corrected": len([i for i in retried if i["passed"]]),
        "retried_cases": len(retried),
        "safety_cases": len(safety_items),
        "safety_rate": round(
            sum(int(i["passed"]) for i in safety_items) / len(safety_items), 4
        ) if safety_items else None,
        "avg_retry": round(sum(i["retry_count"] for i in result_items) / total, 2),
        "evidence": evidence,
        "cost": summarize_cost(items),
        "fail_kinds": dict(sorted(fail_kinds.items(), key=lambda kv: -kv[1])),
        "warnings": [
            {"id": i["id"], "warning": i["warning"]}
            for i in items if i.get("warning")
        ],
        "by_tag": {
            k: {**v, "pass_rate": round(v["passed"] / (v["cases"] or 1), 4)}
            for k, v in sorted(by_tag.items())
        },
        "by_difficulty": {
            k: {**v, "pass_rate": round(v["passed"] / (v["cases"] or 1), 4)}
            for k, v in sorted(by_difficulty.items())
        },
        "failures": [
            {"id": i["id"], "question": i["question"], "fail_kind": i.get("fail_kind", ""),
             "why": i.get("why", ""),
             "sql": " ".join((i.get("sql") or "").split())[:300]}
            for i in items if not i["passed"]
        ],
    }


# ------------------------------------------------------------------ 检索层
def score_retrieval_case(case: dict, docs: list[dict], k: int) -> dict:
    """给一条召回用例打分：期望表有几张被检索到、排第几。

    检索单位是「文档」，一条文档可能同时挂多张表，所以按文档顺序找第一次命中，
    不把多张文档的表摊平 —— 摊平后并列顺序是字典序，MRR 会失真。
    """
    expected = [str(t).lower() for t in case.get("tables") or []]
    seen: list[str] = []
    first_rank: int | None = None
    for i, doc in enumerate(docs or [], 1):
        tables = [str(t).lower() for t in doc.get("tables") or []]
        if first_rank is None and any(t in tables for t in expected):
            first_rank = i
        for t in tables:
            if t not in seen:
                seen.append(t)

    hit = [t for t in expected if t in seen]
    coverage = len(hit) / (len(expected) or 1)
    return {
        "id": case.get("id", ""),
        "question": case.get("question", ""),
        "k": k,
        "expected": expected,
        "hit": hit,
        "missing": [t for t in expected if t not in seen],
        "rank": first_rank,
        "coverage": round(coverage, 4),
        "full_hit": coverage == 1.0,
        "rr": round(1.0 / first_rank, 4) if first_rank else 0.0,
    }


def summarize_retrieval(items: list[dict]) -> dict:
    total = len(items) or 1
    return {
        "cases": len(items),
        "table_coverage": round(sum(i["coverage"] for i in items) / total, 4),
        "full_hit_rate": round(sum(int(i["full_hit"]) for i in items) / total, 4),
        "mrr": round(sum(i["rr"] for i in items) / total, 4),
        "misses": [
            {"id": i["id"], "question": i["question"], "missing": i["missing"],
             "rank": i["rank"]}
            for i in items if not i["full_hit"]
        ],
    }


# ------------------------------------------------------------------ Agent 层
def to_trajectory_case(case: dict) -> TrajectoryCase:
    return TrajectoryCase(
        question=case.get("question", ""),
        required=tuple(case.get("required") or ()),
        forbidden=tuple(case.get("forbidden") or ()),
        max_steps=int(case.get("max_steps", 3)),
        label=case.get("label", ""),
    )


def score_agent_case(case: dict, out: dict) -> dict:
    scored = score_trajectory(
        out.get("trajectory") or [], to_trajectory_case(case), str(out.get("status") or "unknown")
    )
    scored["id"] = case.get("id", "")
    # discouraged 与 forbidden 的区别：forbidden 是「越界，必须判错」，
    # discouraged 只是「多余但无害」——比如保存数据集前先跑一遍只读查询。
    # 把冗余也算作错误，会让准确率变成惩罚风格扣分，而不是衡量答得对不对。
    used = set(scored["calls"])
    redundant = [t for t in case.get("discouraged") or () if t in used]
    if redundant:
        scored["warning"] = "多余调用：" + "、".join(redundant)
    return scored


def summarize_agent(items: list[dict]) -> dict:
    total = len(items) or 1
    calls = sum(len(i["calls"]) for i in items)
    invalid = sum(i["invalid_calls"] for i in items)
    distribution: dict[str, int] = {}
    for item in items:
        for name in item["calls"]:
            distribution[name] = distribution.get(name, 0) + 1
    return {
        "cases": len(items),
        "passed": sum(int(i["passed"]) for i in items),
        "tool_selection_accuracy": round(sum(int(i["passed"]) for i in items) / total, 4),
        "avg_steps": round(sum(i["steps"] for i in items) / total, 2),
        "avg_tool_calls": round(calls / total, 2),
        "invalid_call_rate": round(invalid / calls, 4) if calls else 0.0,
        "tool_distribution": dict(sorted(distribution.items(), key=lambda kv: -kv[1])),
        "warnings": [{"id": i["id"], "warning": i["warning"]}
                     for i in items if i.get("warning")],
        "failures": [
            {"id": i["id"], "question": i["question"], "reasons": i["reasons"],
             "calls": i["calls"]}
            for i in items if not i["passed"]
        ],
    }
