# -*- coding: utf-8 -*-
"""把本地 trace JSONL 打印成一棵树：没有 LangSmith 也能看清一次问答的时间线。

用法：
    # 1) 跑一次问答，把 span 落到本地
    BI_TRACE_LOG=.tmp/traces.jsonl .venv/Scripts/python.exe .tmp/demo_trace.py

    # 2) 打印最近一次问答的树
    .venv/Scripts/python.exe scripts/show_trace.py .tmp/traces.jsonl
    .venv/Scripts/python.exe scripts/show_trace.py .tmp/traces.jsonl --all
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def load(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def group(rows: list[dict]) -> dict[str, list[dict]]:
    """按 trace 分组，组内保持写入顺序（span 结束才落盘，所以子在前、父在后）。"""
    out: dict[str, list[dict]] = {}
    for row in rows:
        out.setdefault(row.get("trace_id") or "?", []).append(row)
    return out


def print_tree(spans: list[dict]) -> None:
    by_parent: dict[str | None, list[dict]] = {}
    for span in spans:
        by_parent.setdefault(span.get("parent_id"), []).append(span)

    root = next((s for s in spans if s.get("parent_id") is None), None)
    if root is None:
        root = spans[-1] if spans else None
    if root is None:
        print("（空 trace）")
        return

    total = max(s.get("elapsed_ms") or 0 for s in spans)

    def walk(node: dict, depth: int = 0) -> None:
        mark = "└─" if depth else "●"
        ms = node.get("elapsed_ms") or 0
        name = node.get("name") or "?"
        kind = node.get("run_type") or ""
        print(f"{'   ' * depth}{mark} {name}  [{kind}]  {ms:.1f} ms")

        detail = node.get("outputs") or {}
        for key in ("status", "row_count", "columns", "attempts", "sql"):
            if key in detail:
                value = detail[key]
                if isinstance(value, list):
                    value = f"{len(value)} 列"
                if key == "sql" and isinstance(value, str):
                    value = value.replace("\n", " ")[:110]
                print(f"{'   ' * (depth + 1)}{key:<10} {value}")
        usage = detail.get("usage") or {}
        if usage:
            print(
                f"{'   ' * (depth + 1)}usage      "
                f"{usage.get('total_tokens')} token / {usage.get('llm_calls')} 次调用"
            )

        for child in by_parent.get(node.get("span_id"), []):
            walk(child, depth + 1)

    print(f"trace {root.get('trace_id')}   总耗时 {total:.1f} ms   span {len(spans)} 个")
    walk(root)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("path", nargs="?", default="data/traces.jsonl")
    parser.add_argument("--all", action="store_true", help="打印全部 trace，而不只是最近一次")
    parser.add_argument("--last", type=int, default=1, help="只打印最近 N 次")
    args = parser.parse_args()

    rows = load(Path(args.path))
    if not rows:
        print(f"没有 trace 记录：{args.path}（先设 BI_TRACE_LOG 再跑一次问答）")
        return

    groups = list(group(rows).items())
    picked = groups if args.all else groups[-args.last:]
    for i, (trace_id, spans) in enumerate(picked):
        if i:
            print()
        print_tree(spans)


if __name__ == "__main__":
    main()
