# -*- coding: utf-8 -*-
"""人工确认：分级、提案、执行、拒绝四条线。

核心不变式：**工具本身永远不写**。真正落盘只发生在批准之后的执行函数里，
所以「模型自己调 save_as_dataset」这件事本身不会改变任何状态。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.hitl import (
    APPROVED,
    DENIED,
    EXPIRED,
    ApprovalStore,
    describe,
    execute,
    needs_confirmation,
    risk_of,
    validate_write,
)
from app.service import ChatBIService
from app.tools import build_tools

NOTES = Path(__file__).resolve().parent.parent / "data" / "schema_notes.md"


@pytest.fixture()
def service(tmp_path):
    db = tmp_path / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline", db_path=db, history_path=tmp_path / "h.db", schema_notes=NOTES,
        vector_path=tmp_path / "v.db", vector_backend="memory",
        datasets_dir=tmp_path / "datasets", audit_path=tmp_path / "a.db",
        memory_path=tmp_path / "memory.json",
        approval_path=tmp_path / "approvals.json",
    )
    return ChatBIService(s)


# ---------------------------------------------------------------- 分级
def test_risk_is_only_write_for_mutating_tools():
    assert risk_of("save_as_dataset") == "write"
    for name in ("list_tables", "describe_table", "search_schema",
                 "search_docs", "lookup_reference", "run_readonly_sql"):
        assert risk_of(name) == "read"


def test_needs_confirmation_filters_only_write_calls():
    calls = [{"name": "list_tables", "args": {}},
             {"name": "save_as_dataset", "args": {"name": "x"}}]
    picked = needs_confirmation(calls)
    assert [c["name"] for c in picked] == ["save_as_dataset"]
    assert needs_confirmation(calls, enabled=False) == []
    assert needs_confirmation([]) == []


# ---------------------------------------------------------------- 登记前校验
def test_validate_write_rejects_missing_name():
    ok, reason, _ = validate_write({"name": "", "sql": "SELECT 1"}, runtime=_FakeRuntime())
    assert ok is False and "名称" in reason


def test_validate_write_rejects_ddl():
    ok, reason, _ = validate_write(
        {"name": "x", "sql": "DROP TABLE orders"}, runtime=_FakeRuntime()
    )
    assert ok is False and reason


class _FakeRuntime:
    """只给 validate_write 提供它真正用到的四个属性。"""

    allowed_tables = {"orders", "products"}
    class _S:
        row_limit = 200
    settings = _S()
    source = None


# ---------------------------------------------------------------- 提案簿
def test_store_dedupes_pending_proposal(tmp_path):
    """LangGraph 恢复时会重跑节点，不去重就会「点一次确认、多一条提案」。"""
    store = ApprovalStore(tmp_path / "ap.json")
    args = {"name": "热销榜", "sql": "SELECT category FROM products"}
    a = store.create("t1", "save_as_dataset", args)
    b = store.create("t1", "save_as_dataset", dict(args))
    assert a.id == b.id
    assert len(store.pending()) == 1


def test_store_persists_and_resolves(tmp_path):
    path = tmp_path / "ap.json"
    store = ApprovalStore(path)
    proposal = store.create("t1", "save_as_dataset", {"name": "n", "sql": "SELECT 1"})

    reloaded = ApprovalStore(path)
    assert reloaded.get(proposal.id) is not None
    assert reloaded.get(proposal.id).status == "pending"

    reloaded.resolve(proposal.id, APPROVED, {"status": "ok"})
    assert ApprovalStore(path).get(proposal.id).status == APPROVED


def test_store_denies_and_expires(tmp_path):
    store = ApprovalStore(tmp_path / "ap.json")
    proposal = store.create("t1", "save_as_dataset", {"name": "n", "sql": "SELECT 1"})
    store.resolve(proposal.id, DENIED)
    assert store.get(proposal.id).status == DENIED

    lazy = ApprovalStore(tmp_path / "ap2.json", ttl=-1.0)   # 立刻过期
    old = lazy.create("t2", "save_as_dataset", {"name": "n2", "sql": "SELECT 2"})
    assert lazy.get(old.id).status == EXPIRED
    assert lazy.pending() == []


def test_describe_states_impact_and_rollback(tmp_path):
    proposal = ApprovalStore(tmp_path / "ap.json").create(
        "t1", "save_as_dataset", {"name": "热销榜", "sql": "SELECT 1"}
    )
    card = describe(proposal)
    assert card["risk"] == "write" and card["reversible"] is True
    assert card["dataset_name"] == "热销榜"
    assert "回滚" in card["rollback"]


# ---------------------------------------------------------------- 执行
def test_approve_creates_dataset_without_switching(service):
    before = len(service.datasets.list())
    active_before = service.active_dataset
    proposal = service.approvals.create("t1", "save_as_dataset", {
        "name": "品类汇总",
        "sql": "SELECT category, COUNT(*) AS n FROM products GROUP BY category",
    })
    out = service._approve_proposal(proposal)
    assert out["status"] == "ok"
    assert out["rows"] >= 2 and out["dataset"].startswith("ds_")
    assert len(service.datasets.list()) == before + 1
    # 刻意不自动切换：用户可能正查着当前库
    assert service.active_dataset == active_before


def test_approve_refuses_empty_result(service):
    before = len(service.datasets.list())
    proposal = service.approvals.create("t1", "save_as_dataset", {
        "name": "空结果",
        "sql": "SELECT * FROM products WHERE id = -1",
    })
    out = service._approve_proposal(proposal)
    assert out["status"] == "no_data"
    assert len(service.datasets.list()) == before


def test_approve_rechecks_sql_before_executing(service):
    """等待确认期间 SQL 被篡改成 DDL，执行前必须再拦一次。"""
    proposal = service.approvals.create("t1", "save_as_dataset", {"name": "坏", "sql": "SELECT 1"})
    proposal.args["sql"] = "DROP TABLE orders"
    out = execute(proposal, service.runtime, service.datasets)
    assert out["status"] == "blocked"


def test_tool_never_writes_itself(service):
    """工具只登记提案、不落盘 —— 这条不变式是整个确认机制的地基。"""
    before = len(service.datasets.list())
    tools = {t.name: t for t in build_tools(service.runtime)}
    out = json.loads(tools["save_as_dataset"].invoke({
        "name": "不该被创建", "sql": "SELECT COUNT(*) AS n FROM orders",
    }))
    assert out["status"] == "awaiting_confirmation"
    assert "确认" in out["note"]
    assert len(service.datasets.list()) == before
    assert service.approvals.pending() == []      # 连提案都没登记：登记在 gate 里做


def test_tool_blocks_invalid_write_request(service):
    tools = {t.name: t for t in build_tools(service.runtime)}
    out = json.loads(tools["save_as_dataset"].invoke({
        "name": "x", "sql": "DELETE FROM orders",
    }))
    assert out["status"] == "blocked" and out["reason"]
