# -*- coding: utf-8 -*-
"""人工确认（human-in-the-loop）：把「会改变状态的动作」挡在执行之前。

系统的执行层是物理只读的（SQLite 用 mode=ro，MySQL 靠只读账号），所以 Agent
能做的变更只剩一种：**把查询结果固化成新数据集**（写磁盘 + 改注册表）。
这里围绕这一件事做三件事，而不是给所有工具都加确认：

1. **分级**：工具按「读 / 写」分两类，只有写类才拦。全都拦等于没拦，
   用户点两次「同意」之后就会开始闭眼点。
2. **提案**：拦下来时不执行，只登记一条提案（SQL、目标名、影响面、可否回滚），
   等人看完再决定。提案落盘，进程重启后仍在。
3. **执行**：批准后才真正跑 SQL、生成 CSV、登记数据集。

一个刻意的不变式：**工具本身永远不写**。`save_as_dataset` 被模型调用时只返回
「已登记，等确认」，真正写入只发生在确认之后的执行函数里。这样即使有人绕过图
直接调工具，也改不了任何状态 —— 安全边界不依赖模型自觉，也不依赖调用顺序。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .db import HistoryStore
from .sql_guard import execute_readonly, syntax_check, validate_sql

# 变更类工具：目前只有一个，但用集合表达，将来加「建视图 / 写回表」不用改判定
WRITE_TOOLS = frozenset({"save_as_dataset"})

PENDING, APPROVED, DENIED, EXPIRED = "pending", "approved", "denied", "expired"


def risk_of(tool_name: str) -> str:
    return "write" if tool_name in WRITE_TOOLS else "read"


def needs_confirmation(tool_calls: list[dict], enabled: bool = True) -> list[dict]:
    """从一批工具调用里挑出必须先确认的；只读调用原样放行。"""
    if not enabled:
        return []
    return [c for c in tool_calls or [] if risk_of(str(c.get("name") or "")) == "write"]


@dataclass
class Proposal:
    id: str
    thread_id: str
    tool: str
    args: dict
    created_at: float = field(default_factory=time.time)
    status: str = PENDING
    result: dict = field(default_factory=dict)

    def public(self) -> dict:
        """给前端 / interrupt 用的最小信息，不带内部字段。"""
        return {
            "id": self.id,
            "thread_id": self.thread_id,
            "tool": self.tool,
            "status": self.status,
            "created_at": self.created_at,
            "args": dict(self.args),
        }

    def as_dict(self) -> dict:
        return {**self.public(), "result": dict(self.result)}


class ApprovalStore:
    """提案登记簿：JSON 落盘，重启不丢；同名同 SQL 的 pending 提案去重。

    去重不是为了省事，而是 LangGraph 的 interrupt 语义决定的：节点在恢复时会
    **从头重新执行一遍**，如果这里不去重，用户每点一次「确认」，库里就多一条
    一模一样的提案。
    """

    def __init__(self, path: str | Path, ttl: float = 900.0) -> None:
        self.path = Path(path)
        self.ttl = float(ttl)
        self._items: dict[str, Proposal] = {}
        self._load()

    # ------------------------------------------------------------ 存储
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for item in (raw.get("items") or {}).values():
            try:
                proposal = Proposal(
                    id=item["id"], thread_id=item.get("thread_id", ""),
                    tool=item.get("tool", ""), args=item.get("args") or {},
                    created_at=float(item.get("created_at", 0)),
                    status=item.get("status", PENDING),
                    result=item.get("result") or {},
                )
            except (KeyError, TypeError, ValueError):
                continue
            self._items[proposal.id] = proposal

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"items": {k: v.as_dict() for k, v in self._items.items()}}
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    # ------------------------------------------------------------ 提案
    def _expire(self) -> None:
        now = time.time()
        changed = False
        for proposal in self._items.values():
            if proposal.status == PENDING and now - proposal.created_at > self.ttl:
                proposal.status = EXPIRED
                changed = True
        if changed:
            self._save()

    def create(self, thread_id: str, tool: str, args: dict) -> Proposal:
        self._expire()
        for proposal in self._items.values():
            if (
                proposal.status == PENDING
                and proposal.thread_id == thread_id
                and proposal.tool == tool
                and proposal.args.get("sql") == args.get("sql")
                and proposal.args.get("name") == args.get("name")
            ):
                return proposal          # 复用：恢复时节点会重跑，必须幂等
        proposal = Proposal(
            id="ap_" + uuid.uuid4().hex[:10], thread_id=thread_id, tool=tool,
            args=dict(args or {}),
        )
        self._items[proposal.id] = proposal
        self._save()
        return proposal

    def get(self, proposal_id: str) -> Proposal | None:
        self._expire()
        return self._items.get(proposal_id)

    def pending(self, thread_id: str | None = None) -> list[dict]:
        self._expire()
        return [
            p.as_dict() for p in self._items.values()
            if p.status == PENDING and (thread_id is None or p.thread_id == thread_id)
        ]

    def resolve(self, proposal_id: str, status: str, result: dict | None = None) -> Proposal | None:
        proposal = self._items.get(proposal_id)
        if proposal is None:
            return None
        proposal.status = status
        proposal.result = dict(result or {})
        self._save()
        return proposal


def validate_write(args: dict, runtime) -> tuple[bool, str, str]:
    """登记前先校验，别让用户确认一条根本跑不通的写操作。"""
    name = str((args or {}).get("name") or "").strip()
    sql = str((args or {}).get("sql") or "").strip()
    if not name:
        return False, "缺少目标数据集名称 name", ""
    if len(name) > 60:
        return False, "数据集名称不能超过 60 个字符", ""
    ok, reason, normalized = validate_sql(
        sql, runtime.allowed_tables, runtime.settings.row_limit
    )
    if ok:
        ok, reason = syntax_check(normalized, source=runtime.source)
    return ok, reason, normalized


def describe(proposal: Proposal, runtime=None) -> dict:
    """给用户看的确认卡片：要做什么、影响什么、能不能退。"""
    args = proposal.args or {}
    return {
        "id": proposal.id,
        "risk": "write",
        "action": "创建新数据集",
        "dataset_name": str(args.get("name") or ""),
        "sql": str(args.get("sql") or ""),
        "impact": "会执行一次只读查询，把结果写成 CSV 并登记到数据集注册表（占用磁盘）",
        "reversible": True,
        "rollback": "删除该数据集即可回滚；不会改动任何已有表的数据",
        "reason": str(args.get("reason") or ""),
        "hint": "确认前不会写任何文件；拒绝则本次动作作废，会话继续",
    }


def execute(proposal: Proposal, runtime, datasets) -> dict:
    """批准后真正执行：跑 SQL -> 生成 CSV -> 导入为新数据集。

    刻意**不**自动激活新数据集：用户可能正查着当前库，中途切换会让上下文错乱。
    返回结果里带 id，前端提示「已创建，可在数据集面板切换」。
    """
    args = proposal.args or {}
    name = str(args.get("name") or "").strip()
    sql = str(args.get("sql") or "").strip()

    # 等待确认期间数据集可能被切换过，执行前必须按当前库再校验一次
    ok, reason, normalized = validate_write({"name": name, "sql": sql}, runtime)
    if not ok:
        return {"status": "blocked", "reason": reason}

    try:
        columns, rows = execute_readonly(
            normalized, runtime.db_path,
            row_limit=runtime.settings.row_limit,
            timeout=runtime.settings.query_timeout,
            source=runtime.source,
        )
    except Exception as exc:
        return {"status": "error", "reason": f"{type(exc).__name__}: {exc}"}

    if not rows:
        return {"status": "no_data", "reason": "查询没有返回任何行，未创建数据集"}

    csv_text = HistoryStore.to_csv(columns, rows)
    try:
        meta = datasets.import_dataset(
            name=name, fmt="csv", content=csv_text,
            notes=str(args.get("reason") or ""),
        )
    except ValueError as exc:
        return {"status": "error", "reason": str(exc)}

    return {
        "status": "ok",
        "dataset": meta.get("id"),
        "dataset_name": name,
        "rows": len(rows),
        "columns": columns,
        "table": meta.get("table"),
        "hint": "已创建，未自动切换；需要时在数据集面板激活",
    }
