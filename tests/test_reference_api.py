# -*- coding: utf-8 -*-
"""外部参考数据的读写：前端能改，且改完立刻作用到工具上。

为什么单独测这一层：
以前汇率/节假日是写死在代码里的常量，改一次要动代码、重启服务；现在改成读写
data/reference.json，前端也就有了「改数字」的入口。既然允许人改，就必须有人拦：
- 值不能是乱七八糟的结构，否则工具会静默退回内置值（表面能用、数字全错）
- 写完必须立刻生效，不能等进程重启
- 坏文件不能把整个工具拖挂
"""
from __future__ import annotations

import json
import os
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import app, service
from app.config import Settings
from app.tools import build_tools, load_reference, normalize_reference, save_reference

REFERENCE = Path(os.environ["BI_REFERENCE_PATH"])


@pytest.fixture(autouse=True)
def clean_file():
    """每个用例从「没有 reference.json」开始，互不残留。"""
    REFERENCE.unlink(missing_ok=True)
    yield
    REFERENCE.unlink(missing_ok=True)


def client() -> TestClient:
    return TestClient(app)


def fake_runtime(settings):
    """lookup_reference 只读 runtime.settings，其余字段给空值即可。"""
    return types.SimpleNamespace(settings=settings, allowed_tables=[], namespace="t", source=None)


# ---------------------------------------------------------------- 接口回环
def test_reference_api_roundtrip():
    c = client()
    got = c.get("/reference")
    assert got.status_code == 200
    body = got.json()
    # 没有文件时给内置值，并且明确告诉前端「这是兜底，不是文件里的」
    assert body["using_builtin"] is True
    assert body["exists"] is False
    assert "汇率" in body["topics"]

    payload = {
        "topics": {"汇率": {"USD/CNY": "6.95"}, "节假日": {"2027 元旦": "1 月 1 日"}},
        "source": "财务部汇率表",
        "updated_at": "2026-12-08",
        "stale": False,
        "note": "接口用例写入",
    }
    saved = c.post("/reference", json=payload)
    assert saved.status_code == 200, saved.text
    assert saved.json()["meta"]["source"] == "财务部汇率表"
    assert saved.json()["using_builtin"] is False

    again = c.get("/reference")
    assert again.json()["topics"]["汇率"]["USD/CNY"] == "6.95"
    assert again.json()["exists"] is True
    # 文件真的落盘了，而不是只改了内存
    on_disk = json.loads(REFERENCE.read_text(encoding="utf-8"))
    assert on_disk["topics"]["节假日"]["2027 元旦"] == "1 月 1 日"


def test_reference_api_rejects_bad_payload():
    c = client()
    assert c.post("/reference", json={"topics": {}}).status_code == 400
    assert c.post("/reference", json={"topics": {"": {"a": "b"}}}).status_code == 400
    assert c.post("/reference", json={"topics": {"汇率": []}}).status_code == 400
    # 校验失败不能留下半个文件，否则下次问答悄悄用坏值
    assert not REFERENCE.exists()


def test_reference_api_value_types_are_coerced():
    """数字也能收：前端输入框是字符串，但 curl 直接传 7.1 不该报错。"""
    c = client()
    r = c.post("/reference", json={"topics": {"汇率": {"USD/CNY": 6.9}}})
    assert r.status_code == 200, r.text
    assert r.json()["topics"]["汇率"]["USD/CNY"] == "6.9"


# ---------------------------------------------------------------- 写盘即生效
def test_saved_reference_takes_effect_in_tool():
    """这条是重点：改完不用重启，工具下一次调用就读到新值。"""
    settings = Settings(reference_path=REFERENCE)
    save_reference(settings, {"汇率": {"USD/CNY": "6.66"}}, source="测试来源", updated_at="2026-12-08")

    tools = {t.name: t for t in build_tools(fake_runtime(settings))}
    out = json.loads(tools["lookup_reference"].invoke({"topic": "汇率"}))
    assert out["status"] == "ok"
    assert out["entries"]["USD/CNY"] == "6.66"
    assert out["source"] == "测试来源"


def test_api_write_is_what_tool_reads_next():
    """接口写、工具读 —— 中间不重启进程，验证同一条链路。"""
    client().post("/reference", json={"topics": {"税率": {"增值税一般税率": "9%（测试）"}}})
    tools = {t.name: t for t in build_tools(fake_runtime(service.settings))}
    out = json.loads(tools["lookup_reference"].invoke({"topic": "税率"}))
    assert out["entries"]["增值税一般税率"] == "9%（测试）"


# ---------------------------------------------------------------- 校验细节
def test_normalize_drops_topic_without_entries():
    """「加主题没填内容」不该在文件里留空壳。"""
    cleaned = normalize_reference({"汇率": {"USD/CNY": " 6.9 "}, "空主题": {}})
    assert cleaned == {"汇率": {"USD/CNY": "6.9"}}


def test_normalize_rejects_empty_entry_key():
    """空条目名要报错：静默丢掉一条汇率，比直接拒绝难查得多。"""
    with pytest.raises(ValueError):
        normalize_reference({"汇率": {"": "x"}})


def test_normalize_limits():
    with pytest.raises(ValueError):
        normalize_reference({"汇率": {"USD/CNY": "x" * 501}})
    with pytest.raises(ValueError):
        normalize_reference({f"主题{i}": {"a": "b"} for i in range(51)})


def test_bad_file_does_not_break_tool(tmp_path):
    """写坏的文件 → 工具回退内置值并说明原因，不抛异常。"""
    bad = tmp_path / "reference.json"
    bad.write_text("{ oops", encoding="utf-8")
    topics, meta = load_reference(Settings(reference_path=bad))
    assert topics["汇率"]["USD/CNY"].startswith("7.10")
    assert "回退" in meta["source"]


def test_save_creates_missing_dir(tmp_path):
    """目录不存在也要能写：第一次在干净机器上点保存不该 500。"""
    target = tmp_path / "nested" / "reference.json"
    save_reference(Settings(reference_path=target), {"汇率": {"USD/CNY": "7.0"}})
    assert target.exists()
