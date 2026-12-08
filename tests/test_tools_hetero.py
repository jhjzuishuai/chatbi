# -*- coding: utf-8 -*-
"""工具异构性：4 个数据类工具之外，文档类与外部类工具各自有独立失败模式。

只给同类工具，考不出「选择」；工具一多，描述里必须写清「什么时候该用我」。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime
from app.tools import build_tools

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "data" / "schema_notes.md"
FAQ = ROOT / "data" / "knowledge" / "faq.md"


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    base = tmp_path_factory.mktemp("hetero")
    db = base / "retail.db"
    init_sample_db(db)
    s = Settings(
        mode="offline", db_path=db, history_path=base / "h.db", schema_notes=NOTES,
        vector_path=base / "v.db", vector_backend="memory", knowledge_path=FAQ,
    )
    return {t.name: t for t in build_tools(BIRuntime(s))}


# ---------------------------------------------------------------- 文档类
def test_search_docs_finds_business_rule(tools):
    """退款规则只写在业务文档里，表结构里没有 —— 这是 search_docs 的独占场景。"""
    out = json.loads(tools["search_docs"].invoke({"query": "退款算不算销售额"}))
    assert out["status"] == "ok"
    assert out["documents"]
    assert "退款" in out["documents"][0]["text"]
    assert out["source"] == "faq.md"


def test_search_docs_returns_score(tools):
    out = json.loads(tools["search_docs"].invoke({"query": "客单价对不上"}))
    assert out["status"] == "ok"
    assert all(0 <= d["score"] <= 1 for d in out["documents"])
    assert out["documents"][0]["score"] >= out["documents"][-1]["score"]


def test_search_docs_no_match_is_explicit(tools):
    out = json.loads(tools["search_docs"].invoke({"query": "zzzz"}))
    assert out["status"] == "no_match" and out["documents"] == []


def test_search_docs_missing_knowledge_file():
    bare = SimpleNamespace(settings=Settings(knowledge_path=Path("/no/such/faq.md")))
    tool = {t.name: t for t in build_tools(bare)}["search_docs"]
    out = json.loads(tool.invoke({"query": "退款"}))
    assert out["status"] == "no_knowledge" and out["reason"]


# ---------------------------------------------------------------- 外部类
def test_lookup_reference_hits_known_topic(tools):
    out = json.loads(tools["lookup_reference"].invoke({"topic": "汇率"}))
    assert out["status"] == "ok" and "USD/CNY" in out["entries"]
    assert out["stale"] is True, "演示数据必须自标过期，不能让模型当成实时汇率"


def test_lookup_reference_unknown_topic_points_to_available(tools):
    out = json.loads(tools["lookup_reference"].invoke({"topic": "股市行情"}))
    assert out["status"] == "not_found"
    assert "汇率" in out["available"]
    assert "不要" in out["hint"]


# ---------------------------------------------------------------- 描述质量
def test_every_description_says_when_to_use_it(tools):
    """工具选错八成不是模型笨，而是描述只写了「我能干什么」。"""
    for name, tool in tools.items():
        text = tool.description or ""
        assert len(text) >= 20, f"{name} 的描述太短"
        assert any(cue in text for cue in
                   ("时用", "先调用", "不要", "才调用", "必要时", "不必")), \
            f"{name} 没有说明使用时机"


def test_write_tool_description_warns_about_confirmation(tools):
    text = tools["save_as_dataset"].description
    assert "确认" in text and "不要" in text


def test_tool_set_has_four_kinds(tools):
    """数据 / 文档 / 外部 / 变更，四类各至少一个。"""
    assert {"list_tables", "describe_table", "search_schema", "run_readonly_sql"} <= set(tools)
    assert "search_docs" in tools          # 文档类
    assert "lookup_reference" in tools     # 外部类
    assert "save_as_dataset" in tools      # 变更类
