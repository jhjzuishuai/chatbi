# -*- coding: utf-8 -*-
"""回归：导入异构数据集后提示词不得残留零售偏见；跨数据集越界提问必须被拒。

起因：live 实测时发现，在「设备传感器」数据集上问「一共有多少订单？」，
模型把零售口径 status='已完成' 硬套到 sensor_readings 上，返回了看似正常的 0。
根因是 _PROMPT / _SYSTEM 写死了「零售分析师」「GMV」「status='已完成'」。
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.config import settings
from app.graph import BIRuntime
from app.llm import OUT_OF_SCOPE_REASON, OUT_OF_SCOPE_SQL, LiveSQLGenerator
from app.react_agent import ReactBIAgent
from app.sql_guard import recoverable


class _FakeLLM:
    """不联网的模型替身：记录收到的 prompt，返回指定文本。"""

    def __init__(self, reply: str = "SELECT 1") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def invoke(self, prompt):
        self.prompts.append(str(prompt))
        return type("_R", (), {"content": self.reply})()


def _live_gen(reply="SELECT 1", tables=None):
    cfg = replace(
        settings, mode="live", api_key="sk-fake", base_url="http://127.0.0.1:1/v1",
        model="fake-chat", agent_mode="workflow",
    )
    gen = LiveSQLGenerator(cfg, tables)
    fake = _FakeLLM(reply)
    gen._llm = fake
    return gen, fake


class _StubGenerator:
    name = "stub-out-of-scope"

    def generate(self, question, context=""):
        return OUT_OF_SCOPE_SQL

    def revise(self, question, context, bad_sql, reason):
        raise AssertionError("越界错误不应进入自纠回环")


def _runtime(tmp_path: Path) -> BIRuntime:
    cfg = replace(
        settings, mode="offline", embedding_backend="hash", vector_backend="memory",
        agent_mode="workflow", db_path=tmp_path / "sample.db",
        history_path=tmp_path / "h.db", audit_path=tmp_path / "a.db",
    )
    return BIRuntime(cfg, db_path=cfg.db_path, notes_path=None, namespace="probe")


# ---------------------------------------------------------------- prompt 动态化
def test_prompt_custom_dataset_has_no_retail_bias():
    gen, fake = _live_gen(tables=["attendance", "dept"])
    assert gen.generate("每个部门的平均工时是多少？", "表 attendance 的结构") == "SELECT 1"
    p = fake.prompts[-1]
    assert "零售" not in p
    assert "status='已完成'" not in p
    assert "GMV" not in p
    assert "attendance, dept" in p
    assert "OUT_OF_SCOPE" in p


def test_prompt_builtin_keeps_retail_rule():
    gen, fake = _live_gen(tables=["orders", "order_items", "products"])
    gen.generate("总销售额", "表 orders 的结构")
    p = fake.prompts[-1]
    assert "status='已完成'" in p
    assert "order_items, orders, products" in p


def test_revise_prompt_is_dataset_aware():
    gen, fake = _live_gen(tables=["sensor_readings"])
    gen.revise("平均温度", "表 sensor_readings 的结构", "SELECT FROM", "语法错误")
    p = fake.prompts[-1]
    assert "sensor_readings" in p
    assert "status='已完成'" not in p
    assert "零售" not in p


# ---------------------------------------------------------------- 哨兵识别
def test_generate_detects_out_of_scope_before_cleaning():
    # clean_llm_sql 会丢掉不含 SELECT/WITH 的输出，所以必须在清洗前拦截
    gen, _ = _live_gen(reply="OUT_OF_SCOPE")
    assert gen.generate("一共有多少订单？", "表 sensor_readings 的结构") == OUT_OF_SCOPE_SQL


def test_revise_detects_out_of_scope():
    gen, _ = _live_gen(reply="out_of_scope")
    assert gen.revise("订单数", "ctx", "SELECT 1", "语法错误") == OUT_OF_SCOPE_SQL


def test_normal_sql_still_cleaned():
    gen, _ = _live_gen(reply="```sql\nSELECT AVG(hours) FROM attendance;\n```")
    assert gen.generate("平均工时", "") == "SELECT AVG(hours) FROM attendance"


# ---------------------------------------------------------------- 图内拒绝
def test_out_of_scope_reason_is_not_recoverable():
    assert recoverable(OUT_OF_SCOPE_REASON) is False


def test_graph_rejects_out_of_scope_without_revise(tmp_path):
    rt = _runtime(tmp_path)
    rt.generator = _StubGenerator()
    out = rt.query("一共有多少订单？")
    assert out["status"] == "blocked"
    assert "当前激活的数据集" in out["reason"]
    assert "revise" not in out["steps"]
    assert out["retry_count"] == 0
    assert out["sql"] == ""


# ---------------------------------------------------------------- ReAct 提示词
def test_react_system_injects_current_tables(tmp_path):
    rt = _runtime(tmp_path)
    rt.allowed_tables = ["sensor_readings"]
    cfg = replace(
        settings, mode="live", api_key="sk-fake", base_url="http://127.0.0.1:1/v1",
        model="fake-chat", agent_mode="react",
    )
    agent = ReactBIAgent(cfg, rt)
    assert "sensor_readings" in agent._system
    assert "零售" not in agent._system
    assert "GMV" not in agent._system
    assert "当前数据集不含相关数据" in agent._system


# ---------------------------------------------------------------- 删除数据集清索引
def test_delete_dataset_clears_vector_namespace(tmp_path):
    """反复「导入 -> 删除」不能在 vectors.db 里留下孤儿 namespace。"""
    from app.service import ChatBIService

    cfg = replace(
        settings, mode="offline", embedding_backend="hash", vector_backend="sqlite",
        agent_mode="workflow", vector_path=tmp_path / "vectors.db",
        datasets_dir=tmp_path / "datasets", history_path=tmp_path / "h.db",
        audit_path=tmp_path / "a.db", schema_notes=tmp_path / "notes.md",
    )
    svc = ChatBIService(cfg)
    meta = svc.import_dataset({
        "name": "临时指标", "format": "csv", "table": "tmp_metrics",
        "content": "k,v\na,1\nb,2\n", "notes": "v 为数值。",
    })
    did = meta["id"]
    assert did in svc.runtime.schema.vectorstore.namespaces()

    out = svc.delete_dataset(did)
    assert out["deleted"] is True
    assert did not in svc.runtime.schema.vectorstore.namespaces()
    assert "builtin" in svc.runtime.schema.vectorstore.namespaces()
