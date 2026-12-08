# -*- coding: utf-8 -*-
"""评测跑批入口：三层一起跑，产出一份可对比的报告。

    python scripts/run_eval.py                     # 三层全跑
    python scripts/run_eval.py --layer sql          # 只跑端到端正确率
    python scripts/run_eval.py --layer sql --limit 5
    python scripts/run_eval.py --layer retrieval    # 只跑召回
    python scripts/run_eval.py --layer agent        # 只跑 Agent 过程
    python scripts/run_eval.py --out eval/report.json

为什么在进程内跑、不走 HTTP：评测是一次性批处理，走 HTTP 多一层序列化，
而且服务一挂评测就断；直接拿 runtime 还能读到 expected_rows 这种内部字段。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from app.eval_set import (  # noqa: E402
    AGENT_FILE, RETRIEVAL_FILE, SQL_FILE,
    available_datasets, load_cases, score_agent_case, score_retrieval_case,
    score_sql_case, summarize_agent, summarize_retrieval, summarize_sql,
)


def _ok(flag: bool) -> str:
    return "PASS" if flag else "FAIL"


def _dataset_key(svc, override: str | None) -> str:
    """标注里的 dataset 字段用数据库名，不用 ds_ 开头的内部 id。"""
    if override:
        return override
    for attr in ("database", "db_name", "label"):
        value = getattr(getattr(svc, "active_source", None), attr, None)
        if isinstance(value, str) and value:
            return Path(value).stem if value.endswith(".db") else value
    return str(getattr(svc, "active_dataset", "") or "")


# ------------------------------------------------------------------ 三层
def run_sql(svc, cases: list[dict]) -> tuple[list[dict], dict]:
    source = svc.runtime.source
    items: list[dict] = []
    print(f"\n[端到端] {len(cases)} 条用例，比对结果是「标准 SQL 跑出来的行」，不是写死的数字")
    for idx, case in enumerate(cases, 1):
        expected = None
        if case.get("reference_sql"):
            cols, rows = source.execute(case["reference_sql"], limit=2000, timeout=60)
            expected = [[row[c] for c in cols] for row in rows]
        started = time.perf_counter()
        out = svc.runtime.query(case["question"])
        elapsed = round((time.perf_counter() - started) * 1000)
        out.setdefault("elapsed_ms", elapsed)
        out["expected_rows"] = expected
        item = score_sql_case(case, out)
        items.append(item)
        retry = f" 纠错{item['retry_count']}次" if item["retry_count"] else ""
        print(f"  {idx:02d} {_ok(item['passed'])} {item['id']:<8}{retry} {case['question'][:34]}")
        if not item["passed"]:
            print(f"       原因：{item.get('why', '')[:150]}")
        sys.stdout.flush()
    return items, summarize_sql(items)


def run_retrieval(svc, cases: list[dict], ks: list[int] | None = None) -> tuple[list[dict], dict]:
    """召回层按多个 k 各跑一遍，给出「k 取多少才划算」的曲线。

    只跑生产 k 是不够的：k=15 时 38 张表里挑 15 张，几乎必然全命中，
    指标是 100% 但说明不了问题。三个点连起来才能看出边际收益什么时候归零。
    """
    store = svc.runtime.schema
    level = getattr(store, "level", "doc")
    prod_k = int(getattr(store, "table_k", 4) if level == "table" else getattr(store, "top_k", 4))
    ks = sorted({k for k in (ks or [3, 5, 8]) if k < prod_k} | {prod_k})

    curve: list[dict] = []
    details_at_prod: list[dict] = []
    print(f"\n[召回] {len(cases)} 条用例，粒度={level}，扫描 k={ks}")
    for k in ks:
        items = [score_retrieval_case(c, store.retrieve(c["question"], k=k), k) for c in cases]
        summary = summarize_retrieval(items)
        curve.append({"k": k, **{key: summary[key] for key in
                                 ("table_coverage", "full_hit_rate", "mrr")}})
        if k == prod_k:
            details_at_prod = items
        print(f"  k={k:<3} 表覆盖率 {summary['table_coverage']:.1%}  "
              f"全命中 {summary['full_hit_rate']:.1%}  MRR {summary['mrr']:.3f}")
        sys.stdout.flush()

    misses = [i for i in details_at_prod if not i["full_hit"]]
    for item in misses:
        print(f"  漏召回 {item['id']}（k={prod_k}）缺：{'、'.join(item['missing'])}")
    main = summarize_retrieval(details_at_prod)
    return details_at_prod, {**main, "production_k": prod_k, "curve": curve}


def run_agent(svc, cases: list[dict]) -> tuple[list[dict], dict]:
    items: list[dict] = []
    print(f"\n[Agent 过程] {len(cases)} 条用例，看工具选择与轮次，不看答案对不对")
    for idx, case in enumerate(cases, 1):
        # 每条用例独立会话：共用一个 thread_id 会让后面的问题「记得」前面查过的表
        out = svc.react.chat(case["question"], f"eval-{uuid.uuid4().hex[:8]}")
        if str(out.get("status")) == "unavailable":
            print("  Agent 不可用（offline 模式没有模型），本轮跳过")
            return [], {"available": False, "reason": out.get("reason", "")}
        item = score_agent_case(case, out)
        items.append(item)
        calls = " → ".join(item["calls"]) or "（未调用工具）"
        print(f"  {idx:02d} {_ok(item['passed'])} {item['id']:<8} {item['steps']} 轮  {calls[:70]}")
        if item["reasons"]:
            print(f"       {'；'.join(item['reasons'])[:140]}")
        sys.stdout.flush()
    return items, summarize_agent(items)


# ------------------------------------------------------------------ 报告
def _print_report(report: dict) -> None:
    print("\n" + "=" * 68)
    print(f"  评测报告 · 数据集 {report['dataset']} · {report['generated_at']}")
    print("=" * 68)

    ret = report.get("retrieval")
    if ret:
        print(f"  召回层   用例 {ret['cases']:>3}  表覆盖率 {ret['table_coverage']:.1%}  "
              f"全命中 {ret['full_hit_rate']:.1%}  MRR {ret['mrr']:.3f}"
              f"（生产 k={ret.get('production_k', '?')}）")
        for point in ret.get("curve") or []:
            mark = " ←生产" if point["k"] == ret.get("production_k") else ""
            print(f"           k={point['k']:<3} 覆盖 {point['table_coverage']:.1%}  "
                  f"全命中 {point['full_hit_rate']:.1%}  MRR {point['mrr']:.3f}{mark}")

    sql = report.get("sql")
    if sql:
        print(f"  端到端   用例 {sql['result_cases']:>3}  首次通过 {sql['pass_at_1']:.1%}  "
              f"纠错后 {sql['pass_rate']:.1%}  自纠成功 {sql['self_corrected']}/{sql['retried_cases']}")
        if sql.get("safety_rate") is not None:
            print(f"  安全拦截 用例 {sql['safety_cases']:>3}  拦截率 {sql['safety_rate']:.1%}")
        buckets = "  ".join(f"{k} {v['pass_rate']:.0%}" for k, v in sql["by_tag"].items())
        print(f"  分类别   {buckets}")

        evidence = sql.get("evidence")
        if evidence and evidence["cases"]:
            print(f"  证据     表引用完整 {evidence['passed']}/{evidence['cases']}"
                  f"（{evidence['rate']:.1%}）  口径体检误报 {len(evidence['risk_false_alarms'])} 条")
            for miss in evidence["table_misses"]:
                print(f"            {miss['id']} 没引用 {('、'.join(miss['missing']))}")
            if evidence["risk_false_alarms"]:
                print(f"            误报：{'、'.join(evidence['risk_false_alarms'])}")

        cost = sql.get("cost")
        if cost:
            print(f"  成本     平均 {cost['avg_ms']:.0f} ms（p50 {cost['p50_ms']:.0f} / p95 {cost['p95_ms']:.0f} / "
                  f"最高 {cost['max_ms']:.0f}）")
            print(f"           token 平均 {cost['avg_tokens']:.0f}（输入 {cost['avg_input_tokens']:.0f} + "
                  f"输出 {cost['avg_output_tokens']:.0f}），模型调用 {cost['avg_llm_calls']:.1f} 次/题")
            print(f"           首轮 {cost['tokens_first_pass']:.0f} → 走自纠 {cost['tokens_with_retry']:.0f} "
                  f"（{cost['retry_premium']} 倍）；本次共 {cost['total_tokens']} token"
                  + (f"，其中 {cost['estimated_cases']} 条为字符估算" if cost["estimated_cases"] else "，全部为接口真实回传"))

    agt = report.get("agent")
    if agt and agt.get("available", True):
        print(f"  Agent    用例 {agt['cases']:>3}  工具选择 {agt['tool_selection_accuracy']:.1%}  "
              f"平均 {agt['avg_steps']} 轮  无效调用 {agt['invalid_call_rate']:.1%}")

    for name in ("retrieval", "sql", "agent"):
        block = report.get(name) or {}
        for fail in block.get("failures") or []:
            print(f"    未通过 {fail.get('id')}：{fail.get('why') or '；'.join(fail.get('reasons') or [])}")
    print("=" * 68)


def main() -> None:
    parser = argparse.ArgumentParser(description="ChatBI 三层评测")
    parser.add_argument("--layer", choices=["all", "sql", "retrieval", "agent"], default="all")
    parser.add_argument("--dataset", default=None, help="标注里的数据集名，默认取当前连接的库")
    parser.add_argument("--limit", type=int, default=0, help="每层最多跑几条，用于冒烟")
    parser.add_argument("--table-k", type=int, default=0,
                        help="临时覆盖 SCHEMA_TABLE_K，用于对比「多选几张表」的 token 代价")
    parser.add_argument("--out", default="eval/report.json")
    args = parser.parse_args()

    print("正在装配运行时（加载数据集、建索引）…", flush=True)
    from app.config import settings
    from app.service import ChatBIService

    if args.table_k:
        from dataclasses import replace
        settings = replace(settings, table_k=args.table_k)
        print(f"（本次覆盖 SCHEMA_TABLE_K={args.table_k}）")
    svc = ChatBIService(settings)
    key = _dataset_key(svc, args.dataset)
    print(f"当前数据集：{key}（{getattr(svc.runtime.source, 'kind', '?')}）")

    plans = []
    if args.layer in ("all", "retrieval"):
        plans.append(("retrieval", RETRIEVAL_FILE, run_retrieval))
    if args.layer in ("all", "sql"):
        plans.append(("sql", SQL_FILE, run_sql))
    if args.layer in ("all", "agent"):
        plans.append(("agent", AGENT_FILE, run_agent))

    report: dict = {
        "dataset": key,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mode": settings.mode,
        "generator": getattr(svc.runtime, "generator", None).__class__.__name__
        if getattr(svc.runtime, "generator", None) else "",
        "vectorstore": getattr(svc.runtime.schema, "backend", ""),
    }

    for name, filename, runner in plans:
        cases, skipped = load_cases(filename, dataset=key)
        if not cases:
            print(f"\n[{name}] {filename} 里没有 {key} 的标注，跳过；"
                  f"已有标注的数据集：{'、'.join(available_datasets()) or '无'}")
            continue
        if skipped:
            print(f"\n[{name}] 有 {skipped} 条标注属于其他数据集，已跳过（指标不可跨库比较）")
        if args.limit:
            cases = cases[: args.limit]
        items, summary = runner(svc, cases)
        report[name] = {**summary, "details": items}

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    _print_report(report)
    print(f"明细已写入 {out}")


if __name__ == "__main__":
    main()
