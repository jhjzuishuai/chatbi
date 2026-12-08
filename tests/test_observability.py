# -*- coding: utf-8 -*-
"""可观测性开关：默认全关、本地记录能串成树、有 Key 才走 LangSmith。

这块最容易出的问题是「配了半截」——有 Key 但没开开关，结果以为在追踪、
实际什么都没传；或者反过来，把一个假 Key 打开，让每次问答都在后台重试上报。
所以每条分支都单独锁一次。
"""
from __future__ import annotations

import json

import pytest

from app import observability

_ENV_KEYS = (
    "LANGSMITH_API_KEY", "LANGSMITH_TRACING", "LANGSMITH_PROJECT",
    "LANGCHAIN_API_KEY", "LANGCHAIN_TRACING_V2", "LANGCHAIN_PROJECT",
    "BI_TRACE_LOG",
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    observability.setup(force=True)
    yield
    monkeypatch.undo()
    observability.setup(force=True)


def rows(path):
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def test_default_is_off(tmp_path):
    state = observability.setup(force=True)
    assert state["enabled"] is False
    assert state["langsmith"] is False and state["local"] is False
    assert "LANGSMITH_API_KEY" in state["reason"]

    with observability.span("x") as rec:
        rec.log(a=1)
    assert observability.current_run_id() == ""
    assert not list(tmp_path.iterdir())


def test_local_log_builds_tree(tmp_path, monkeypatch):
    log = tmp_path / "traces.jsonl"
    monkeypatch.setenv("BI_TRACE_LOG", str(log))
    state = observability.setup(force=True)
    assert state["local"] is True and state["langsmith"] is False

    with observability.span("bi.workflow", inputs={"question": "上海万象城店销售额"}) as outer:
        with observability.span("sql.execute", run_type="tool", inputs={"sql": "SELECT 1"}) as inner:
            inner.log(row_count=1, columns=["a"])
        outer.log(status="ok")

    rows_ = rows(log)
    assert [r["name"] for r in rows_] == ["sql.execute", "bi.workflow"]  # 子先结束先落盘
    child, parent = rows_[0], rows_[1]
    assert child["parent_id"] == parent["span_id"]
    assert child["trace_id"] == parent["trace_id"] == parent["span_id"]
    assert child["outputs"]["row_count"] == 1
    assert parent["elapsed_ms"] >= child["elapsed_ms"]


def test_local_run_id_usable(tmp_path, monkeypatch):
    monkeypatch.setenv("BI_TRACE_LOG", str(tmp_path / "t.jsonl"))
    observability.setup(force=True)
    with observability.span("bi.workflow") as rec:
        assert observability.current_run_id() == rec.span_id
        out = observability.attach({"status": "ok"}, rec)
    assert out["trace"]["backend"] == "local"
    assert out["trace"]["run_id"] == rec.span_id


def test_key_without_flag_stays_off(monkeypatch):
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_fake")
    state = observability.setup(force=True)
    assert state["langsmith"] is False
    assert "TRACING" in state["reason"]


def test_key_with_flag_wires_both_env_names(monkeypatch):
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_fake")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_PROJECT", "rag-chatbi")
    state = observability.setup(force=True)
    assert state["langsmith"] is True
    # 老变量也要写，否则 langchain / langgraph 里读 LANGCHAIN_* 的那部分会漏报
    import os
    assert os.environ["LANGCHAIN_TRACING_V2"] == "true"
    assert os.environ["LANGCHAIN_PROJECT"] == "rag-chatbi"


def test_traced_decorator_is_passthrough_when_off(tmp_path, monkeypatch):
    monkeypatch.setenv("BI_TRACE_LOG", str(tmp_path / "t.jsonl"))
    observability.setup(force=True)
    calls = []

    @observability.traced("demo")
    def work(x):
        calls.append(x)
        return x * 2

    assert work(3) == 6
    assert calls == [3]
    assert rows(tmp_path / "t.jsonl")[0]["outputs"]["result"] == 6
