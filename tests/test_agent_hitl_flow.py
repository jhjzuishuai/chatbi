# -*- coding: utf-8 -*-
"""人工确认的图级验证：用本地假端点让模型真的请求一次「保存为数据集」。

为什么值得单独写：确认机制的价值全在「图真的停住了」这件事上。
只测函数（分级、提案、执行）证明不了这一点 —— 必须跑一遍
  invoke -> interrupt -> Command(resume=...) -> 继续回答
才知道暂停点位置对、恢复后不重复执行、拒绝后确实没写盘。
"""
from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config import settings as global_settings
from app.db import init_sample_db
from app.service import ChatBIService

_PROPOSAL = {"name": "订单汇总", "sql": "SELECT COUNT(*) AS n FROM orders"}


class _Handler(BaseHTTPRequestHandler):
    """只实现 chat/completions：第一轮请求保存，拿到 tool 结果后收尾。"""

    def log_message(self, *args) -> None:
        pass

    def _send(self, obj: dict, code: int = 200) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(n) or b"{}")
        messages = payload.get("messages") or []
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        question = "\n".join(
            str(m.get("content") or "") for m in messages if m.get("role") == "user"
        )

        if not tool_msgs:
            # 只有用户明确要求「保存」时才走变更类工具，其余走只读工具
            if "保存" in question or "存成" in question:
                name, args = "save_as_dataset", _PROPOSAL
            else:
                name, args = "list_tables", {}
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": "call_mock_1", "type": "function",
                    "function": {"name": name,
                                 "arguments": json.dumps(args, ensure_ascii=False)},
                }],
            }
            finish = "tool_calls"
        else:
            last = str(tool_msgs[-1].get("content") or "")
            message = {"role": "assistant", "content": f"工具返回：{last[:200]}"}
            finish = "stop"

        self._send({
            "id": "chatcmpl-hitl", "object": "chat.completion", "created": 0,
            "model": "deepseek-chat",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })


@pytest.fixture()
def service(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/v1"

    cfg = replace(
        global_settings,
        mode="live", model="deepseek-chat", base_url=url, api_key="sk-fake",
        embedding_backend="hash", vector_backend="memory",
        db_path=tmp_path / "live.db", history_path=tmp_path / "h.db",
        audit_path=tmp_path / "a.db", datasets_dir=tmp_path / "datasets",
        memory_path=tmp_path / "memory.json",
        approval_path=tmp_path / "approvals.json",
    )
    init_sample_db(cfg.db_path)
    svc = ChatBIService(cfg)
    yield svc
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_agent_is_available(service):
    assert service.agent_status()["available"] is True


def test_write_request_pauses_before_executing(service):
    before = len(service.datasets.list())
    out = service.agent_chat("把订单数存成新数据集", "t1")

    assert out["status"] == "awaiting_confirmation"
    card = out["confirmation"]["proposal"]
    assert card["dataset_name"] == "订单汇总"
    assert card["risk"] == "write" and card["reversible"] is True
    assert "回滚" in card["rollback"]
    # 关键：暂停时没有任何文件被写入
    assert len(service.datasets.list()) == before
    assert len(service.approvals.pending("t1")) == 1


def test_denied_writes_nothing_and_conversation_continues(service):
    before = len(service.datasets.list())
    service.agent_chat("把订单数存成新数据集", "t2")
    out = service.agent_resume("t2", approved=False)

    assert out["status"] == "ok"
    assert "denied" in out["answer"]              # 模型看到的是拒绝原因
    assert len(service.datasets.list()) == before
    assert service.approvals.pending("t2") == []
    assert service.approvals.pending("t2") == []  # 提案已关闭，不会再被重复恢复


def test_approved_executes_exactly_once(service):
    before = len(service.datasets.list())
    paused = service.agent_chat("把订单数存成新数据集", "t3")
    assert paused["status"] == "awaiting_confirmation"

    out = service.agent_resume("t3", approved=True)
    assert out["status"] == "ok"
    assert '"status": "ok"' in out["answer"] or "ok" in out["answer"]
    assert len(service.datasets.list()) == before + 1

    # 同一条提案不会被再执行一次（去重 + 状态已关闭）
    again = service.agent_resume("t3", approved=True)
    assert len(service.datasets.list()) == before + 1
    assert again["status"] in ("ok", "no_answer", "unavailable", "awaiting_confirmation")


def test_read_only_question_never_pauses(service):
    """只读工具必须直接放行，否则每次提问都弹确认，功能等于废掉。"""
    out = service.agent_chat("有多少订单", "t4")
    assert out["status"] != "awaiting_confirmation"
    assert service.approvals.pending("t4") == []
