# -*- coding: utf-8 -*-
"""长期记忆：偏好抽取、摘要压缩、注入提示词。

两个刻意的「不做」：
- 不从普通问句里猜偏好（没有「以后 / 默认 / 一律」就不记），否则一次性需求
  会变成长期约束，下一轮和真偏好打架；
- 不用第二个模型做摘要，规则可复现、离线可跑、能写测试。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.conversation import Turn
from app.memory import LongTermMemory, extract_preferences, summarize_turns
from app.react_agent import build_system_prompt


# ---------------------------------------------------------------- 抽取
def test_plain_question_extracts_nothing():
    """「按品类统计销售额」是一次性需求，不是长期约定。"""
    assert extract_preferences("按品类统计销售额") == []
    assert extract_preferences("最近 3 个月卖得最好的商品") == []


def test_explicit_unit_preference_is_recorded():
    assert {"key": "金额单位", "value": "万元"} in extract_preferences("以后金额都用万元")


def test_explicit_dimension_and_caliber():
    dims = extract_preferences("以后都按品类看")
    assert {"key": "默认维度", "value": "品类"} in dims
    caliber = extract_preferences("以后只看已完成订单")
    assert {"key": "数据口径", "value": "仅已完成"} in caliber


def test_duplicate_values_in_one_sentence_are_collapsed():
    found = extract_preferences("以后都用万元，记住用万元")
    assert found.count({"key": "金额单位", "value": "万元"}) == 1


# ---------------------------------------------------------------- 存与取
def test_observe_increments_hits_and_persists(tmp_path):
    path = tmp_path / "memory.json"
    mem = LongTermMemory(path)
    mem.observe("t1", "以后金额都用万元")
    mem.observe("t1", "记住，以后金额都用万元")

    prefs = {p["key"]: p for p in mem.preferences("t1")}
    assert prefs["金额单位"]["value"] == "万元"
    assert prefs["金额单位"]["hits"] == 2

    reloaded = LongTermMemory(path)
    assert reloaded.preferences("t1")[0]["value"] == "万元"


def test_set_preference_validates(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    with pytest.raises(ValueError):
        mem.set_preference("t1", "", "万元")
    assert mem.set_preference("t1", "金额单位", "千元")["value"] == "千元"


# ---------------------------------------------------------------- 压缩
def _turns(n: int) -> list[Turn]:
    return [
        Turn(question=f"问题{i}", rewritten=f"问题{i}", tables=["orders"], status="ok")
        for i in range(n)
    ]


def test_compact_skips_when_history_is_short(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    out = mem.compact("t1", _turns(3), keep=4)
    assert out["compacted"] is False
    assert mem.summary("t1") == ""


def test_compact_summarizes_older_turns(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    out = mem.compact("t1", _turns(6), keep=2)
    assert out["compacted"] is True and out["dropped"] == 4
    summary = mem.summary("t1")
    assert "问题0" in summary and "问题3" in summary
    assert "问题5" not in summary, "最近 2 轮保持原文，不进摘要"


def test_compact_accumulates_and_caps_lines(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    mem.compact("t1", _turns(20), keep=2)
    mem.compact("t1", _turns(40), keep=2)
    lines = [ln for ln in mem.summary("t1").splitlines() if ln.strip()]
    assert len(lines) <= 12
    assert "问题37" in mem.summary("t1")      # 保留的是较近的一段
    assert "问题38" not in mem.summary("t1")  # 最近 2 轮仍保持原文


def test_summarize_turns_reports_missing_tables(tmp_path):
    text = summarize_turns([Turn(question="随便问问", rewritten="随便问问", tables=[])])
    assert "未命中表" in text


# ---------------------------------------------------------------- 注入
def test_render_is_empty_without_memory(tmp_path):
    assert LongTermMemory(tmp_path / "memory.json").render("nobody") == ""


def test_render_contains_preferences_and_summary(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    mem.set_preference("t1", "金额单位", "万元")
    mem.compact("t1", _turns(6), keep=2)
    block = mem.render("t1")
    assert "金额单位" in block and "万元" in block
    assert "摘要" in block


def test_memory_reaches_system_prompt(tmp_path):
    """记忆不能只存在文件里，必须真的进提示词，否则等于没做。"""
    mem = LongTermMemory(tmp_path / "memory.json")
    mem.set_preference("t1", "金额单位", "万元")
    runtime = SimpleNamespace(namespace="builtin", allowed_tables={"orders", "products"})

    plain = build_system_prompt(runtime)
    injected = build_system_prompt(runtime, mem.render("t1"))
    assert "金额单位" not in plain
    assert "金额单位：万元" in injected
    assert "{dataset}" not in injected          # 占位符必须都替换掉
    assert "orders, products" in injected


def test_snapshot_returns_prompt_block(tmp_path):
    mem = LongTermMemory(tmp_path / "memory.json")
    mem.set_preference("t1", "数据口径", "仅已完成")
    snap = mem.snapshot("t1")
    assert snap["preferences"][0]["key"] == "数据口径"
    assert "仅已完成" in snap["prompt_block"]
