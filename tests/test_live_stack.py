# -*- coding: utf-8 -*-
"""live 全链路回归：用本地 OpenAI 兼容假端点证明「大模型真的被调用了」。

不联网、不需要任何真实 API Key。测试在 127.0.0.1 起一个假服务，同时模拟
  - DeepSeek 的 /v1/chat/completions（含 tool_calls，用来跑 ReAct）
  - 阿里云百炼的 /v1/embeddings
然后断言每个环节都发出了真实 HTTP 请求，而不是悄悄退回 offline 规则模板。

意义：用户填自己的 Key 之前，pytest 就能证明 live 代码路径没有退化；
面试时也能说清「哪一行真的把请求发给模型、发的是什么」。

其中 test_bailian_batch_limit_* 专门复现百炼 text-embedding-v3
「单次最多 10 条」的 400 限制，防止 embedding 分批逻辑以后被改坏。
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config import Settings, settings as global_settings
from app.db import init_sample_db
from app.embeddings import build_embeddings
from app.graph import BIRuntime
from app.llm import LiveSQLGenerator
from app.react_agent import ReactBIAgent
from app.schema_store import build_schema_store
from app.service import ChatBIService

_GOOD_SQL = "SELECT COUNT(*) AS 订单数 FROM orders"
_BAD_SQL = "SELECT FROM orders WHERE"


class _Recorder:
    """记录假服务收到的每一个请求，供断言「确实联网调用了模型」。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.lock = threading.Lock()
        # 模拟百炼的单次批量上限；None = 不限制
        self.max_batch: int | None = None

    def add(self, path: str, payload: dict) -> None:
        with self.lock:
            self.calls.append((path, payload))

    def count(self, suffix: str = "") -> int:
        with self.lock:
            return sum(1 for p, _ in self.calls if p.endswith(suffix))

    def payloads(self, suffix: str) -> list[dict]:
        with self.lock:
            return [b for p, b in self.calls if p.endswith(suffix)]

    def last(self, suffix: str) -> dict:
        items = self.payloads(suffix)
        return items[-1] if items else {}


class _Handler(BaseHTTPRequestHandler):
    """最小 OpenAI 兼容实现：只实现 chat/completions 与 embeddings。"""

    def log_message(self, *args) -> None:  # 不往 stderr 打访问日志
        pass

    def _read(self) -> dict:
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _send(self, obj: dict, code: int = 200) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _embeddings(self, payload: dict) -> tuple[dict, int]:
        texts = payload.get("input") or []
        if isinstance(texts, str):
            texts = [texts]

        # 复现百炼真实报错：单次请求文本条数 > 10 就 400
        limit = getattr(self.server.recorder, "max_batch", None)
        if limit and len(texts) > limit:
            return {
                "error": {
                    "message": (
                        "<400> InternalError.Algo.InvalidParameter: Value error, "
                        f"batch size is invalid, it should not be larger than {limit}.: "
                        "input.contents"
                    ),
                    "type": "invalid_request_error",
                    "code": "400",
                }
            }, 400

        vectors = []
        for text in texts:
            digest = hashlib.md5(str(text).encode("utf-8")).digest()
            # 确定性 16 维伪向量：同文本同向量，够跑余弦检索
            vectors.append([round(b / 127.5 - 1.0, 6) for b in digest[:16]])
        return {
            "object": "list",
            "data": [
                {"object": "embedding", "index": i, "embedding": vec}
                for i, vec in enumerate(vectors)
            ],
            "model": payload.get("model", "text-embedding-v3"),
            "usage": {"prompt_tokens": 0, "total_tokens": 0},
        }, 200

    def _chat(self, payload: dict) -> dict:
        messages = payload.get("messages") or []
        joined = "\n".join(str(m.get("content") or "") for m in messages)
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        tools = payload.get("tools")

        if tools and not has_tool_result:
            # 第一轮：模型自主决定先调 list_tables（ReAct 的 tool calling）
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": "call_mock_1", "type": "function",
                    "function": {"name": "list_tables", "arguments": "{}"},
                }],
            }
            finish = "tool_calls"
        elif tools and has_tool_result:
            message = {"role": "assistant", "content": "已查到 5 张表，总销售额 5151.0。"}
            finish = "stop"
        elif "错误原因" in joined or "上一条 SQL" in joined:
            # revise 提示词：把错误回灌后，模型重写一条正确 SQL
            message = {"role": "assistant", "content": _GOOD_SQL}
            finish = "stop"
        elif "演示自纠" in joined:
            # 故意产出语法错误，触发 LangGraph 的条件边回环
            message = {"role": "assistant", "content": _BAD_SQL}
            finish = "stop"
        else:
            message = {"role": "assistant", "content": _GOOD_SQL}
            finish = "stop"

        return {
            "id": "chatcmpl-mock", "object": "chat.completion", "created": 0,
            "model": payload.get("model", "deepseek-chat"),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    def do_POST(self) -> None:
        payload = self._read()
        self.server.recorder.add(self.path, payload)
        if self.path.endswith("/embeddings"):
            obj, code = self._embeddings(payload)
            self._send(obj, code)
        elif self.path.endswith("/chat/completions"):
            self._send(self._chat(payload))
        else:
            self._send({"error": f"unexpected path {self.path}"}, 404)


@pytest.fixture(scope="module")
def mock_openai():
    recorder = _Recorder()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.recorder = recorder
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", recorder
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def live_settings(url: str, tmp_path, **overrides) -> Settings:
    """构造一份「DeepSeek chat + 百炼 embedding」的 live 配置，全部落在 tmp_path。"""
    base = dict(
        mode="live",
        model="deepseek-chat",
        base_url=url,
        api_key="sk-fake-deepseek",
        embedding_backend="openai",
        embedding_model="text-embedding-v3",
        embedding_base_url=url,
        embedding_api_key="sk-fake-bailian",
        vector_backend="memory",
        db_path=tmp_path / "live.db",
        history_path=tmp_path / "history.db",
        audit_path=tmp_path / "audit.db",
        datasets_dir=tmp_path / "datasets",
        agent_mode="workflow",
    )
    base.update(overrides)
    return replace(global_settings, **base)


# ---------------------------------------------------------------- 1. chat 生成
def test_live_generator_really_calls_chat_model(mock_openai, tmp_path):
    url, rec = mock_openai
    cfg = live_settings(url, tmp_path)
    generator = LiveSQLGenerator(cfg)

    before = rec.count("/chat/completions")
    sql = generator.generate("已完成订单的总销售额是多少？", "表 orders(amount, status)")

    assert generator.name == "deepseek-chat"          # 不是 offline-rule-based
    assert sql.upper().startswith("SELECT")
    assert rec.count("/chat/completions") == before + 1, "必须真的发一次 chat 请求"
    body = rec.last("/chat/completions")
    assert body["model"] == "deepseek-chat"
    assert any("总销售额" in str(m.get("content")) for m in body["messages"])
    assert "tools" not in body                        # SQL 生成链路不需要工具


# ---------------------------------------------------------------- 2. 模型自纠错
def test_live_revise_feeds_error_back_to_model(mock_openai, tmp_path):
    url, rec = mock_openai
    generator = LiveSQLGenerator(live_settings(url, tmp_path))

    before = rec.count("/chat/completions")
    fixed = generator.revise("演示自纠", "表 orders", _BAD_SQL, 'near "FROM": syntax error')

    assert fixed == _GOOD_SQL
    assert rec.count("/chat/completions") == before + 1
    sent = json.dumps(rec.last("/chat/completions"), ensure_ascii=False)
    assert _BAD_SQL in sent and "syntax error" in sent, "错误 SQL 与失败原因必须回灌给模型"


# ---------------------------------------------------------------- 3. 百炼语义向量
def test_bailian_embeddings_really_called_and_index_persists(mock_openai, tmp_path):
    url, rec = mock_openai
    cfg = live_settings(url, tmp_path, vector_backend="sqlite",
                        vector_path=tmp_path / "vectors.db")
    init_sample_db(cfg.db_path)

    embeddings, meta = build_embeddings(cfg)
    assert meta["backend"] == "openai" and meta["semantic"] is True

    before = rec.count("/embeddings")
    vec = embeddings.embed_query("GMV 口径")
    assert len(vec) == 16 and rec.count("/embeddings") == before + 1

    store = build_schema_store(cfg, cfg.db_path, global_settings.schema_notes, "live-ns")
    assert store.backend["embedding"]["backend"] == "openai"
    assert store.backend["vectorstore"]["backend"] == "sqlite"
    assert len(store) >= 5
    assert (tmp_path / "vectors.db").exists(), "语义向量必须落进持久化向量库"
    assert rec.count("/embeddings") > before + 1, "建索引时要对每条 schema 文档调 embedding"
    assert store.retrieve("GMV 怎么算", 2), "语义向量要能真的检索出文档"


# ---------------------------------------------------------------- 3b. 百炼批量上限
def test_bailian_batch_limit_is_respected_when_building_index(mock_openai, tmp_path):
    """复现真实故障：text-embedding-v3 单次 >10 条会 400。

    16 条 schema 文档建索引时必须自动切成多批，每个请求 input 都不超过 10，
    否则 build_schema_store 会抛 BadRequestError（和用户自检第 3/4 步一样）。
    """
    from langchain_openai import OpenAIEmbeddings

    url, rec = mock_openai
    cfg = live_settings(url, tmp_path, vector_backend="memory")
    init_sample_db(cfg.db_path)

    rec.max_batch = 10
    try:
        # 先证明「假端点确实会拒绝超量批次」，避免测试假通过：
        # 绕过适配层，直接用底层 SDK 一次发 16 条
        raw = OpenAIEmbeddings(
            model="text-embedding-v3", base_url=url, api_key="sk-fake-bailian",
            check_embedding_ctx_length=False, chunk_size=1000,
            max_retries=0, timeout=10,
        )
        with pytest.raises(Exception) as caught:
            raw.embed_documents([f"doc-{i}" for i in range(16)])
        assert "batch size" in str(caught.value).lower()

        # 再证明走项目自己的 OpenAICompatEmbeddings 分批后能成功建索引
        before = rec.count("/embeddings")
        store = build_schema_store(cfg, cfg.db_path, global_settings.schema_notes, "batch-ns")
        bodies = rec.payloads("/embeddings")[before:]
        sizes = [
            len(p.get("input") or []) if isinstance(p.get("input"), list) else 1
            for p in bodies
        ]

        assert sizes, "建索引必须真的调用 embedding 端点"
        assert max(sizes) <= 10, f"有请求超过百炼上限：{sizes}"
        assert len(sizes) >= 2, "16 条文档至少要分 2 批"
        assert sum(sizes) >= len(store) >= 5, "每条 schema 文档都要被向量化"
        assert store.backend["embedding"]["batch_size"] == cfg.embedding_batch_size
        assert store.retrieve("GMV 怎么算", 2), "分批写入的向量要能正常检索"
    finally:
        rec.max_batch = None


# ---------------------------------------------------------------- 4. live 图的自纠是模型重写
def test_live_graph_self_correction_is_llm_rewrite(mock_openai, tmp_path):
    url, rec = mock_openai
    cfg = live_settings(url, tmp_path)
    runtime = BIRuntime(cfg)

    before = rec.count("/chat/completions")
    result = runtime.query("演示自纠 总销售额")

    assert result["mode"] == "live"
    assert result["generator"] == "deepseek-chat"
    assert result["status"] == "ok"
    assert result["retry_count"] >= 1 and "revise" in result["steps"]
    assert result["corrections"][0]["strategy"] == "llm-rewrite", "不是规则降级，是模型重写"
    assert rec.count("/chat/completions") >= before + 2, "生成 + 重写至少两次模型调用"


# ---------------------------------------------------------------- 5. 真 ReAct 工具调用
def test_react_agent_really_binds_and_calls_tools(mock_openai, tmp_path):
    url, rec = mock_openai
    cfg = live_settings(url, tmp_path)
    runtime = BIRuntime(cfg)
    agent = ReactBIAgent(cfg, runtime)

    assert agent.status()["available"] is True
    before = rec.count("/chat/completions")
    out = agent.chat("有哪些表？", "thread-live-1")

    assert out["status"] == "ok" and out["answer"]
    assert "list_tables" in out["tools_used"]
    kinds = [step["kind"] for step in out["trajectory"]]
    assert "decision" in kinds and "tool_result" in kinds and "answer" in kinds
    bodies = rec.payloads("/chat/completions")[before:]
    assert bodies and bodies[0].get("tools"), "bind_tools 必须把 4 个工具的 schema 发给模型"
    assert rec.count("/chat/completions") >= before + 2, "决策 + 工具结果回灌后继续推理"


# ---------------------------------------------------------------- 6. 开关真的生效
def test_agent_mode_react_routes_query_through_model(mock_openai, tmp_path):
    url, rec = mock_openai
    cfg = live_settings(url, tmp_path, agent_mode="react")
    service = ChatBIService(cfg)

    view = service.config_view()
    assert view["llm_in_use"] is True and view["active_path"] == "react"
    before = rec.count("/chat/completions")
    result = service.ask("有哪些表？")

    assert result["agent_mode"] == "react"
    assert result["source"] == "react-agent"
    assert result["generator"] == "deepseek-chat"
    assert rec.count("/chat/completions") > before, "/query 在 react 模式下必须走模型"
    assert result.get("tools_used"), "要带上模型自主选工具的轨迹"
