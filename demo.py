# -*- coding: utf-8 -*-
"""零依赖离线端到端演示。

在 D:/rag 下执行：python demo.py
不需要 API Key、不需要外部向量数据库、不联网；导入演示用完即清理。
覆盖：Schema RAG / Text2SQL / Agent 自纠 / 安全拦截 / 数据导入 /
RAG 后端对比评测 / ReAct 状态 / 离线评测 / 历史与指标。
"""
from __future__ import annotations

import json
import sqlite3
import sys

from app.config import settings
from app.db import init_sample_db
from app.service import ChatBIService

CSV = (
    "month,store,revenue,orders\n"
    "2026-01,北京,12000,35\n"
    "2026-01,上海,9800,28\n"
    "2026-02,北京,15000,42\n"
    "2026-02,深圳,7600,19\n"
)


def _print(title: str, payload, limit: int = 1100) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str)[:limit])


class InjectionGenerator:
    """只用于演示：模拟模型生成了一条危险 SQL，验证条件边会不会拦住它。"""

    name = "demo-injection"

    def generate(self, question: str, context: str = "") -> str:
        return "DROP TABLE orders"


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    init_sample_db(settings.db_path)
    # 清空演示指标：只清表内容、不删文件。服务正在运行时 history.db 被连接占用，
    # 删文件在 Windows 上会失败；清表是幂等的，演示与 Web 服务可以同时跑。
    if settings.history_path.exists():
        conn = sqlite3.connect(settings.history_path)
        try:
            conn.execute("DELETE FROM queries")
            conn.commit()
        finally:
            conn.close()
    svc = ChatBIService(settings)
    # 演示脚本始终从内置库开始，不受上次激活的数据集影响
    svc.activate_dataset("builtin")
    print(f"模式：{settings.mode}｜生成器：{svc.runtime.generator.name}"
          f"｜Schema 文档：{len(svc.runtime.schema)} 条"
          f"｜授权表：{', '.join(sorted(svc.runtime.allowed_tables))}")
    print(f"RAG 后端：{svc.runtime.schema.backend['embedding']['backend']}"
          f" + {svc.runtime.schema.backend['vectorstore']['backend']}"
          f"（namespace={svc.runtime.schema.namespace}）")

    _print("1. 聚合问答（带引用与执行路径）", svc.ask("一共有多少订单？"))
    _print("2. GMV 口径（只统计已完成）", svc.ask("已完成订单的总销售额是多少？"))
    _print("3. 多表 JOIN", svc.ask("每个品类的销售额"))

    original = svc.runtime.generator
    svc.runtime.generator = InjectionGenerator()
    _print("4. 注入演示：模型输出 DROP TABLE，条件边直接拦截", svc.ask("帮我删掉订单表"))
    svc.runtime.generator = original

    fixed = svc.ask("演示自纠")
    _print("5. Agent 自纠（语法错误 -> 回灌重写 -> 重新校验）", {
        "status": fixed["status"], "steps": fixed["steps"],
        "retry_count": fixed["retry_count"], "attempts": fixed["attempts"],
        "answer": fixed["answer"],
    })

    created = None
    try:
        meta = svc.import_dataset({
            "name": "演示·门店月度指标", "format": "csv", "table": "store_metrics",
            "content": CSV, "notes": "revenue 为月度营收（元），orders 为当月订单数。",
        })
        created = meta["id"]
        _print("6. 导入自定义数据集（自动激活 + 热重建 RAG）", {
            "id": created, "rows": meta["rows"], "tables": meta["tables"],
            "indexed_documents": meta["indexed_documents"], "activated": meta["activated"],
        })
        _print("7. 在新数据集上提问", {
            "question": "数据概况",
            "sql": svc.ask("数据概况")["sql"],
            "rows": len(svc.ask("数据概况")["rows"]),
        })
    finally:
        if created:
            svc.delete_dataset(created)
        svc.activate_dataset("builtin")
        print("\n（演示数据集已清理，已切回内置零售库）")

    _print("8. RAG 后端与索引", svc.rag_view(), limit=1400)
    _print("9. Embedding 策略对比评测", svc.evaluate_embeddings(k=4), limit=1600)
    _print("10. ReAct Agent 状态", svc.agent_status())
    _print("11. 离线评测", svc.evaluate(), limit=2000)
    _print("12. 运行指标", svc.metrics())
    _print("13. 查询历史（最近一条）", svc.history(1)[0])


if __name__ == "__main__":
    main()
