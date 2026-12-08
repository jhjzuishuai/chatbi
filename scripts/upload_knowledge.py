# -*- coding: utf-8 -*-
"""不用前端，把一份业务规则文档挂到指定数据集上。

三种「上传」方式，任选其一：

    1) 命令行（推荐，离线也能用，不需要服务在跑）
       .venv/Scripts/python.exe scripts/upload_knowledge.py --dataset builtin --file rules.md
       .venv/Scripts/python.exe scripts/upload_knowledge.py --dataset builtin --text "## 退款口径\n退款不计入销售额"
       .venv/Scripts/python.exe scripts/upload_knowledge.py --dataset builtin --clear

    2) HTTP（服务在跑时，curl 一行搞定）
       curl -X POST http://127.0.0.1:8000/datasets/builtin/knowledge \
            -H "Content-Type: application/json" \
            -d "{\"text\": \"$(cat rules.md)\"}"

    3) 直接丢文件（最土也最快）
       把文件存成 data/knowledge/<数据集id>.md 即可，查询时按路径现读，不用重启。

三种方式写的是同一个文件：data/knowledge/<数据集id>.md。
写入后立刻生效（检索是查询时读文件，不建索引）；空的 --text / --clear 表示退回全局 faq.md。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from app.config import Settings  # noqa: E402
from app.ingest import DatasetManager  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="给指定数据集挂一份业务规则文档")
    parser.add_argument("--dataset", default="builtin", help="数据集 id，默认 builtin")
    parser.add_argument("--file", default="", help="规则文档路径（markdown / 纯文本）")
    parser.add_argument("--text", default="", help="直接给文本内容，与 --file 二选一")
    parser.add_argument("--clear", action="store_true", help="清空专属规则，退回全局 faq.md")
    parser.add_argument("--list", action="store_true", help="列出哪些数据集已有专属规则")
    args = parser.parse_args()

    settings = Settings()
    manager = DatasetManager(
        settings.datasets_dir, settings.db_path, settings.schema_notes,
        max_rows=settings.max_upload_rows, knowledge_dir=settings.knowledge_dir,
    )

    if args.list:
        print(f"规则目录：{manager.knowledge_dir}")
        print(f"全局兜底：{settings.knowledge_path}")
        rows = []
        for item in manager.list():
            p = manager.knowledge_path_for(item["id"])
            rows.append((item["id"], item.get("name", ""), "专属" if p.exists() else "全局"))
        for did, name, scope in rows:
            print(f"  {did:<12} {scope:<4} {name}")
        return 0

    body = args.text
    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(f"文件不存在：{path}", file=sys.stderr)
            return 2
        body = path.read_text(encoding="utf-8")
    if args.clear:
        body = ""

    try:
        manager.update_knowledge(args.dataset, body)
    except ValueError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 2

    target = manager.knowledge_path_for(args.dataset)
    if body.strip():
        print(f"已写入：{target}（{len(body.strip())} 字）")
        print("已生效：该数据集的问答现在优先用这份规则；下次查询即可看到。")
    else:
        print(f"已清空：{target}")
        print(f"已回退：改用全局规则库 {settings.knowledge_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
