# -*- coding: utf-8 -*-
"""可观测性：LangSmith 追踪（有 Key 才开）+ 本地 JSONL 降级（默认关）。

为什么需要这一层
----------------
`trace_id` 原先只是一个 12 位流水号：审计表能查到「问过什么、SQL 是什么」，
但查不到「这次为什么失败」——7 个节点各自跑了多久、哪一次重写把错的救回来、
token 花在选表还是生成。LangSmith 能把一次问答串成一棵树，但它的数据在境外，
内网和客户库不能开。所以做成双通道：

    LANGSMITH_API_KEY + LANGSMITH_TRACING=true   → 上传 LangSmith，拿到可查的 run id
    BI_TRACE_LOG=data/traces.jsonl               → 只写本地文件离线看树（不上传任何东西）

两个都不配 = 完全不记录（默认），对现有行为、性能、测试零影响。
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

_TRUE = {"1", "true", "yes", "on"}

_state: dict[str, Any] = {
    "ready": False,
    "langsmith": False,
    "local": False,
    "log_path": None,
    "project": "",
    "reason": "",
}

# 当前所在的 span：父子关系靠它串，contextvar 天然支持并发请求互不串线
_current: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "bi_trace_span", default=None
)


def _brief(value: Any, limit: int = 600) -> Any:
    """把入参/出参收敛成「能进 JSON、不会把整张表写进日志」的样子。"""
    if isinstance(value, dict):
        return {str(k): _brief(v, limit) for k, v in list(value.items())[:12]}
    if isinstance(value, (list, tuple)):
        head = [_brief(v, limit) for v in list(value)[:5]]
        if len(value) > 5:
            head.append(f"…共 {len(value)} 项")
        return head
    if isinstance(value, (str, int, float, bool)) or value is None:
        text = value if not isinstance(value, str) else value
        return text[:limit] if isinstance(text, str) and len(text) > limit else text
    try:
        return _brief(str(value), limit)
    except Exception:
        return "<unserializable>"


def setup(force: bool = False) -> dict:
    """读环境变量决定开哪条通道。幂等，重复调用直接返回现状。"""
    if _state["ready"] and not force:
        return status()

    project = (
        os.getenv("LANGSMITH_PROJECT") or os.getenv("LANGCHAIN_PROJECT") or "rag-chatbi"
    ).strip()
    key = (os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY") or "").strip()
    flag = (os.getenv("LANGSMITH_TRACING") or os.getenv("LANGCHAIN_TRACING_V2") or "").strip().lower()

    on = bool(key) and flag in _TRUE
    reason = ""
    if not key:
        reason = "未配置 LANGSMITH_API_KEY"
    elif not on:
        reason = "LANGSMITH_TRACING 未开启"

    if on:
        # 新旧变量一起写：langsmith 0.16 读 LANGSMITH_*，老代码与大量教程用 LANGCHAIN_*
        os.environ["LANGSMITH_TRACING"] = "true"
        os.environ["LANGSMITH_API_KEY"] = key
        os.environ["LANGSMITH_PROJECT"] = project
        os.environ["LANGCHAIN_TRACING_V2"] = "true"
        os.environ["LANGCHAIN_API_KEY"] = key
        os.environ["LANGCHAIN_PROJECT"] = project
        try:
            import langsmith  # noqa: F401  只为确认依赖真的在
        except Exception:
            on, reason = False, "langsmith 未安装"

    log = (os.getenv("BI_TRACE_LOG") or "").strip()
    local = bool(log) and log.lower() not in ("off", "0", "false")

    _state.update(
        ready=True,
        langsmith=on,
        local=local,
        log_path=Path(log) if local else None,
        project=project,
        reason=reason,
    )
    return status()


def status() -> dict:
    return {
        "enabled": bool(_state["langsmith"] or _state["local"]),
        "langsmith": bool(_state["langsmith"]),
        "local": bool(_state["local"]),
        "project": _state["project"],
        "log_path": str(_state["log_path"]) if _state["log_path"] else "",
        "reason": _state["reason"],
    }


def enabled() -> bool:
    return bool(_state["langsmith"] or _state["local"])


class Span:
    """一次操作（一次问答 / 一个节点 / 一次 SQL 执行）。"""

    def __init__(self, name: str, run_type: str = "chain", inputs: Any = None):
        self.name = name
        self.run_type = run_type
        self.inputs = _brief(inputs)
        self.outputs: dict[str, Any] = {}
        self.span_id = uuid.uuid4().hex[:16]
        self.trace_id = self.span_id
        self.parent_id: str | None = None
        self.started = time.perf_counter()
        self.elapsed_ms = 0.0
        # _ls 是上下文管理器，_tree 是它 __enter__ 返回的 RunTree。
        # 只有 RunTree 才有 .end()；早先只存了上下文管理器，调 .end() 必然
        # AttributeError 而被静默吞掉，run 永远停在 pending、耗时是空。
        self._ls: Any = None
        self._tree: Any = None
        self.error: str = ""

    def log(self, **kwargs: Any) -> "Span":
        """补记结果。失败也不会抛出——观测不能影响主流程。"""
        try:
            for k, v in kwargs.items():
                self.outputs[k] = _brief(v)
        except Exception:
            pass
        return self

    @property
    def run_id(self) -> str:
        """LangSmith 打开时给真实 run id，否则退回本地 span id。"""
        if self._tree is not None:
            try:
                return str(self._tree.id)
            except Exception:
                pass
        return self.span_id


class _NullSpan(Span):
    """未开启时的空对象：调用方代码不用写 if。"""

    def __init__(self) -> None:
        super().__init__("", "chain", None)

    def log(self, **kwargs: Any) -> "_NullSpan":
        return self


def _finish(rec: Span) -> None:
    rec.elapsed_ms = round((time.perf_counter() - rec.started) * 1000, 2)
    if rec._tree is not None:
        try:
            # end() 只补上 outputs 与 error，真正把 end_time 打回服务端的是 __exit__
            rec._tree.end(outputs=rec.outputs or None, error=rec.error or None)
        except Exception:
            pass
    if rec._ls is not None:
        try:
            rec._ls.__exit__(None, None, None)
        except Exception:
            pass
    rec._tree = None
    rec._ls = None
    if _state["local"]:
        _write(rec)


def _write(rec: Span) -> None:
    path: Path | None = _state["log_path"]
    if not path:
        return
    line = json.dumps(
        {
            "ts": round(time.time(), 3),
            "trace_id": rec.trace_id,
            "span_id": rec.span_id,
            "parent_id": rec.parent_id,
            "name": rec.name,
            "run_type": rec.run_type,
            "elapsed_ms": rec.elapsed_ms,
            "inputs": rec.inputs,
            "outputs": rec.outputs,
        },
        ensure_ascii=False,
        default=str,
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


@contextlib.contextmanager
def span(name: str, run_type: str = "chain", inputs: Any = None) -> Iterator[Span]:
    """包住一段工作：自动挂到父 span 下，结束时记耗时与结果。"""
    if not enabled():
        yield _NullSpan()
        return

    rec = Span(name, run_type, inputs)
    parent = _current.get()
    if parent is not None:
        rec.parent_id = parent.span_id
        rec.trace_id = parent.trace_id

    token = _current.set(rec)
    if _state["langsmith"]:
        try:
            from langsmith.run_helpers import trace

            rec._ls = trace(
                name=name,
                run_type=run_type,
                inputs=rec.inputs if isinstance(rec.inputs, dict) else {"input": rec.inputs},
            )
            rec._tree = rec._ls.__enter__()
        except Exception:
            rec._ls = None
            rec._tree = None
    try:
        yield rec
    except Exception as exc:
        rec.error = f"{type(exc).__name__}: {exc}"
        rec.log(error=rec.error)
        raise
    finally:
        _finish(rec)
        _current.reset(token)


def traced(name: str | None = None, run_type: str = "chain"):
    """装饰器版：名字默认取函数名，未开启时是纯透传（零开销）。"""

    def decorate(fn):
        label = name or getattr(fn, "__name__", "span")

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if not enabled():
                return fn(*args, **kwargs)
            payload = {"args": _brief(args[1:] if args else ()), "kwargs": _brief(kwargs)}
            with span(label, run_type=run_type, inputs=payload) as rec:
                out = fn(*args, **kwargs)
                rec.log(result=_brief(out))
                return out

        return wrapper

    return decorate


def current_span() -> Span | None:
    return _current.get()


def current_run_id() -> str:
    """当前 span 的 id：有 LangSmith 就是 run id，否则是本地 span id。"""
    rec = _current.get()
    return rec.run_id if rec is not None else ""


def attach(result: dict, rec: Span | None = None) -> dict:
    """把本次 trace 的标识挂到返回结果上，前端/审计表据此跳转或检索。"""
    rec = rec or _current.get()
    if rec is None or not enabled():
        return result
    try:
        result["trace"] = {
            "run_id": rec.run_id,
            "backend": "langsmith" if _state["langsmith"] else "local",
            "project": _state["project"],
        }
    except Exception:
        pass
    return result
