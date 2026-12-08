# -*- coding: utf-8 -*-
"""参数扫描基准评测：把「调了参数感觉更准」变成可复现的对比表。

对多组 (top_k, embedding_dim) 分别重建 SchemaStore，跑同一份标注集，
输出 Recall@k / MRR / 构建耗时，前端评测看板直接画成对比图。

这是面试里最有说服力的一块：能说明为什么选 256 维、top_k=4。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Iterable

from .evaluate import SCHEMA_CASES, evaluate_schema
from .schema_store import SchemaStore

DEFAULT_GRID: tuple[tuple[int, int], ...] = (
    (2, 64), (2, 256), (4, 64), (4, 128), (4, 256), (6, 256), (6, 512), (8, 256),
)


def run_one(
    db_path: str | Path,
    notes_path: str | Path | None,
    top_k: int,
    dim: int,
    k: int = 4,
) -> dict:
    t0 = time.perf_counter()
    # 这里固定用文档级检索：本脚本比的是「取几段文档 × 向量维度」的组合，
    # 表级检索下 k 的含义变成「选几张表」，网格扫描会失去意义。
    store = SchemaStore(db_path, notes_path, dim=dim, top_k=top_k)
    build_ms = round((time.perf_counter() - t0) * 1000, 2)
    t1 = time.perf_counter()
    result = evaluate_schema(store, k=k)
    eval_ms = round((time.perf_counter() - t1) * 1000, 2)
    return {
        "top_k": top_k,
        "dim": dim,
        "label": f"k={top_k} / d={dim}",
        "recall_at_k": result["recall_at_k"],
        "mrr": result["mrr"],
        "indexed_documents": len(store),
        "build_ms": build_ms,
        "eval_ms": eval_ms,
    }


def sweep(
    db_path: str | Path,
    notes_path: str | Path | None,
    grid: Iterable[tuple[int, int]] = DEFAULT_GRID,
    k: int = 4,
) -> dict:
    grid = tuple(grid)  # 生成器只能消费一次，先固化
    rows = [run_one(db_path, notes_path, top_k, dim, k=k) for top_k, dim in grid]
    # 排序依据：先 Recall，再 MRR，最后维度小的优先（省内存）
    ranked = sorted(rows, key=lambda r: (-r["recall_at_k"], -r["mrr"], r["dim"]))
    baseline = next((r for r in rows if r["top_k"] == 4 and r["dim"] == 256), rows[0])
    best = ranked[0]
    tied = [r for r in rows if r["recall_at_k"] == best["recall_at_k"]
            and r["mrr"] == best["mrr"]]
    # 指标打平时选最省的配置，这是工程上更合理的默认
    best = min(tied, key=lambda r: r["dim"])
    return {
        "k": k,
        "level": "doc",
        "cases": len(SCHEMA_CASES),
        "grid": [{"top_k": t, "dim": d} for t, d in grid],
        "results": rows,
        "baseline": baseline,
        "best": best,
        "conclusion": (
            f"在当前标注集上，{best['label']} 取得 Recall@{k}={best['recall_at_k']}、"
            f"MRR={best['mrr']}；共 {len(tied)} 组配置打平，按维度最小选 {best['dim']} 维作为默认。"
        ),
    }


def delta_table(result: dict) -> list[dict]:
    """给前端画「相对基线变化」的轻量数据。"""
    base = result["baseline"]
    return [
        {
            "label": r["label"],
            "recall_delta": round(r["recall_at_k"] - base["recall_at_k"], 4),
            "mrr_delta": round(r["mrr"] - base["mrr"], 4),
        }
        for r in result["results"]
    ]
