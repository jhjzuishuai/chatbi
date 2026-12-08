# -*- coding: utf-8 -*-
"""多轮会话：追问改写、上下文摘要、轮次上限。"""
from __future__ import annotations

from app.conversation import ConversationStore, Turn, is_followup, rewrite


def test_turn_as_dict():
    t = Turn(question="Q", rewritten="R", sql="SELECT 1", tables=["orders"])
    d = t.as_dict()
    assert d["question"] == "Q" and d["rewritten"] == "R"
    assert d["tables"] == ["orders"] and "created_at" in d


def test_is_followup_detects_short_questions():
    assert is_followup("那按月呢") is True
    assert is_followup("再看看") is True
    assert is_followup("改成按品类") is True
    assert is_followup("一共有多少订单？") is False
    assert is_followup("") is False


def test_rewrite_without_history_is_noop():
    q, changed = rewrite("那按月呢", [])
    assert q == "那按月呢" and changed is False
    q2, changed2 = rewrite("一共有多少订单？", [])
    assert q2 == "一共有多少订单？" and changed2 is False


def test_rewrite_keeps_standalone_question():
    history = [Turn("一共有多少订单？", "一共有多少订单？")]
    q, changed = rewrite("每个品类的销售额", history)
    assert q == "每个品类的销售额" and changed is False


def test_rewrite_appends_previous_topic():
    history = [Turn("GMV 是多少", "已完成订单的总销售额是多少？")]
    q, changed = rewrite("那按月呢", history)
    assert changed is True
    assert "总销售额" in q and "按月" in q  # 追问被补全成可独立检索的问题


def test_rewrite_dimension_switch():
    history = [Turn("订单数", "一共有多少订单？")]
    q, changed = rewrite("换成按品类", history)
    assert changed is True and "品类" in q


def test_store_append_turns_and_context():
    store = ConversationStore(max_turns=20)
    store.append("t1", Turn("Q1", "R1", sql="SELECT 1"))
    store.append("t1", Turn("Q2", "R2", sql="SELECT 2"))
    assert len(store.turns("t1")) == 2
    assert store.last("t1").question == "Q2"
    ctx = store.context("t1")
    assert "Q1" in ctx and "Q2" in ctx and "SELECT 1" in ctx
    assert "SELECT" not in store.context("not-exist")


def test_store_respects_max_turns():
    store = ConversationStore(max_turns=3)
    for i in range(6):
        store.append("t", Turn(f"Q{i}", f"R{i}"))
    turns = store.turns("t")
    assert len(turns) == 3
    assert [t.question for t in turns] == ["Q3", "Q4", "Q5"]


def test_store_threads_and_clear():
    store = ConversationStore()
    store.append("a", Turn("Q", "R"))
    store.append("b", Turn("Q", "R"))
    assert {x["thread_id"] for x in store.threads()} == {"a", "b"}
    store.clear("a")
    assert store.turns("a") == [] and len(store.turns("b")) == 1
    store.clear()
    assert store.threads() == []
