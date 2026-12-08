# -*- coding: utf-8 -*-
"""业务规则文档的归属：专属规则优先、全局兜底、两个数据集不串味。

为什么单独测这一层：
规则（退款算不算销售额）跨库通用，但口径会冲突；如果只有一份全局文档，
零售商的数据集会把「退款不计入销售额」的规则套到采购数据上，而且不会报错。
所以这里断言三件事：专属文件能覆盖全局、没有专属时明确标 global、两个数据集互不干扰。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import app
from app.config import Settings
from app.db import init_sample_db
from app.graph import BIRuntime
from app.ingest import DatasetManager
from app.tools import build_tools, load_reference

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "data" / "schema_notes.md"
FAQ = ROOT / "data" / "knowledge" / "faq.md"
REFERENCE = ROOT / "data" / "reference.json"


def make_runtime(base: Path, knowledge: Path | None) -> BIRuntime:
    db = base / "retail.db"
    if not db.exists():
        init_sample_db(db)
    settings = Settings(
        mode="offline", db_path=db, history_path=base / "h.db", schema_notes=NOTES,
        vector_path=base / "v.db", vector_backend="memory", knowledge_path=FAQ,
    )
    return BIRuntime(settings, knowledge_path=knowledge)


def search(runtime: BIRuntime, query: str) -> dict:
    tools = {t.name: t for t in build_tools(runtime)}
    return json.loads(tools["search_docs"].invoke({"query": query}))


# ---------------------------------------------------------------- 兜底与覆盖
def test_without_dataset_file_uses_global_and_says_so(tmp_path):
    """没有专属规则时用全局 faq.md，但必须标 global + 提示「未必适用」。"""
    out = search(make_runtime(tmp_path, None), "退款算不算销售额")
    assert out["status"] == "ok"
    assert out["scope"] == "global"
    assert out["source"] == "faq.md"
    assert "未必适用" in out["note"]


def test_dataset_file_overrides_global(tmp_path):
    """专属文件存在时用专属的，并且不再带全局提示。"""
    own = tmp_path / "knowledge" / "builtin.md"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text("## 退款规则\n本项目退款即冲减销售额，退款单也算销售额。\n", encoding="utf-8")

    out = search(make_runtime(tmp_path, own), "退款算不算销售额")
    assert out["scope"] == "dataset"
    assert out["source"] == "builtin.md"
    assert "note" not in out
    assert "冲减销售额" in out["documents"][0]["text"]


def test_two_datasets_do_not_mix(tmp_path):
    """同一时刻两个数据集各自的规则必须互不可见 —— 这一条就是防「串味」。"""
    base = tmp_path
    retail = base / "knowledge" / "ds_retail.md"
    purchase = base / "knowledge" / "ds_purchase.md"
    retail.parent.mkdir(parents=True, exist_ok=True)
    retail.write_text("## 退款规则\n零售口径：退款不计入销售额。\n", encoding="utf-8")
    purchase.write_text("## 退货规则\n采购口径：退货金额计入采购成本冲减。\n", encoding="utf-8")

    a = search(make_runtime(base / "a", retail), "退款规则")
    b = search(make_runtime(base / "b", purchase), "退货规则")
    assert "零售口径" in a["documents"][0]["text"]
    assert "采购口径" in b["documents"][0]["text"]
    assert "采购口径" not in json.dumps(a, ensure_ascii=False)


# ---------------------------------------------------------------- 数据集管理器
@pytest.fixture()
def manager(tmp_path):
    return DatasetManager(
        tmp_path / "datasets", tmp_path / "retail.db", NOTES,
        knowledge_dir=tmp_path / "knowledge",
    )


def test_manager_write_read_clear(manager):
    """写入 → 读到 → 清空后 scope=none（退回全局）。"""
    assert manager.knowledge_text("builtin")["scope"] == "none"

    manager.update_knowledge("builtin", "## 规则\n退款不计入销售额。")
    got = manager.knowledge_text("builtin")
    assert got["scope"] == "dataset"
    assert "退款不计入销售额" in got["text"]
    assert Path(got["path"]).name == "builtin.md"

    manager.update_knowledge("builtin", "")
    assert manager.knowledge_text("builtin")["scope"] == "none"
    assert not Path(got["path"]).exists()


def test_manager_rejects_unknown_dataset(manager):
    with pytest.raises(ValueError):
        manager.update_knowledge("ds_missing", "x")


# ---------------------------------------------------------------- 外部参考
def test_reference_reads_file(tmp_path):
    """外部参考改成读文件：来源与更新日期由文件给出，改文件即生效。"""
    path = tmp_path / "reference.json"
    path.write_text(json.dumps({
        "source": "财务部汇率表",
        "updated_at": "2026-12-01",
        "stale": False,
        "topics": {"汇率": {"USD/CNY": "6.95"}},
    }, ensure_ascii=False), encoding="utf-8")

    topics, meta = load_reference(Settings(reference_path=path))
    assert topics["汇率"]["USD/CNY"] == "6.95"
    assert meta == {"source": "财务部汇率表", "stale": False, "updated_at": "2026-12-01"}


def test_reference_bad_file_falls_back(tmp_path):
    """坏 JSON 不能让工具整体挂掉：回退内置值，并在 source 里写明原因。"""
    path = tmp_path / "reference.json"
    path.write_text("{ 这不是 json", encoding="utf-8")

    topics, meta = load_reference(Settings(reference_path=path))
    assert topics["汇率"]["USD/CNY"].startswith("7.10")
    assert "回退" in meta["source"]
    assert meta["stale"] is True


def test_reference_missing_file_uses_builtin(tmp_path):
    topics, meta = load_reference(Settings(reference_path=tmp_path / "nope.json"))
    assert "税率" in topics
    assert meta["source"] == "builtin-reference"


def test_reference_tool_reports_source(tmp_path):
    """工具返回必须带来源，模型才能说出「这个汇率是哪天的」。"""
    runtime = make_runtime(tmp_path, None)
    runtime.settings = Settings(
        mode="offline", db_path=tmp_path / "retail.db", history_path=tmp_path / "h.db",
        schema_notes=NOTES, vector_path=tmp_path / "v.db", vector_backend="memory",
        knowledge_path=FAQ, reference_path=REFERENCE,
    )
    tools = {t.name: t for t in build_tools(runtime)}
    out = json.loads(tools["lookup_reference"].invoke({"topic": "汇率"}))
    assert out["status"] == "ok"
    assert out["source"] == "内置演示数据（非实时）"
    assert out["updated_at"] == "2026-12-08"


# ---------------------------------------------------------------- 接口
def test_api_knowledge_roundtrip():
    """不上前端也能上传：POST 写、GET 读，清空后回到 none。"""
    client = TestClient(app)
    payload = {"text": "## 接口写入的规则\n退款不计入销售额，接口用例专用。"}

    r = client.post("/datasets/builtin/knowledge", json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["knowledge"]["scope"] == "dataset"

    got = client.get("/datasets/builtin/knowledge")
    assert got.status_code == 200
    assert "接口用例专用" in got.json()["text"]

    r = client.post("/datasets/builtin/knowledge", json={"text": ""})
    assert r.status_code == 200
    assert r.json()["knowledge"]["scope"] == "none"


def test_api_knowledge_unknown_dataset_404():
    client = TestClient(app)
    assert client.get("/datasets/ds_missing/knowledge").status_code == 404
    assert client.post("/datasets/ds_missing/knowledge", json={"text": "x"}).status_code == 404
