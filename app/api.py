# -*- coding: utf-8 -*-
"""FastAPI 服务层：静态前端 + 问答 / 流式 / 数据字典 / 审计 / 评测 / 缓存等接口。

前端是 web/ 下的免构建 ES Modules 应用，通过 /static 挂载；
后端只提供 JSON 与 SSE，不再把 HTML 塞进 Python 字符串。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .auth import guard, require_api_key
from .config import settings
from .service import ChatBIService
from .stream import sse

service = ChatBIService(settings)

app = FastAPI(
    title="Retail Insight BI",
    version="0.3.0",
    description="Schema RAG + LangGraph + 自纠错 Agent + Text2SQL 的数据问答中台（含 Web 控制台）",
)

WEB_DIR = Path(settings.web_dir)
WEB_DIR.mkdir(parents=True, exist_ok=True)


class NoCacheStaticFiles(StaticFiles):
    """前端文件名不带内容哈希，必须让浏览器每次回源校验。

    `FileResponse` 只带 last-modified，浏览器会按启发式规则直接吃本地缓存 ——
    于是改完 `web/js` 刷新页面还是旧代码，新加的功能「看不见」，还以为是后端没生效
    （这个坑真踩过：数据集详情里新加的入口只有 Ctrl+F5 才出现）。
    no-cache 的意思是「可以缓存，但每次拿 ETag 回来问」：没变回 304 不费流量，变了立刻更新。

    为什么不用 `@app.middleware("http")`：静态文件是流式响应，中间件改 headers
    对它不生效（试过，给 JSON 响应加得上、给 FileResponse 加不上），所以在源头加。
    """

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


app.mount("/static", NoCacheStaticFiles(directory=str(WEB_DIR)), name="static")


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    show_sql: bool = True
    thread_id: str | None = Field(default=None, max_length=64)
    use_cache: bool = True


class StreamRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    thread_id: str | None = Field(default=None, max_length=64)


class DatasetImportRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    format: str = Field(default="csv", pattern="^(csv|json)$")
    content: str = Field(..., min_length=1, max_length=5 * 1024 * 1024)
    table: str | None = Field(default=None, max_length=64)
    notes: str = Field(default="", max_length=20000)


class NotesRequest(BaseModel):
    notes: str = Field(..., max_length=20000)


class KnowledgeRequest(BaseModel):
    """数据集专属业务规则文档。空字符串 = 清空，退回全局规则库。"""

    text: str = Field(default="", max_length=200_000)


class ReferenceRequest(BaseModel):
    """外部参考数据（汇率 / 单位换算 / 节假日 / 税率）。

    值统一按文字存：这些东西最终要拼进提示词，保持「7.10（演示数据）」这样的
    来源标注比存成浮点数更有用 —— 模型能看见「这是哪来的、什么时候的」。
    """

    topics: dict[str, Any] = Field(default_factory=dict)
    source: str = Field(default="本地编辑", max_length=200)
    updated_at: str = Field(default="", max_length=32)
    stale: bool = False
    note: str = Field(default="", max_length=2000)


class RelationsRequest(BaseModel):
    """人工声明表关系：一行一条，空字符串表示清空（退回自动探测）。"""

    text: str = Field(default="", max_length=20000)


class DdlRequest(BaseModel):
    text: str = Field(default="", max_length=1_000_000)


class DatabaseConnectRequest(BaseModel):
    """直连数据库的注册信息。密码只在服务端使用，任何响应都不回传。"""

    name: str = Field(default="", max_length=60)
    host: str = Field(default="127.0.0.1", max_length=128)
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = Field(default="root", max_length=64)
    password: str = Field(default="", max_length=256)
    database: str = Field(..., min_length=1, max_length=64)
    notes: str = Field(default="", max_length=20000)


class AgentChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    thread_id: str | None = Field(default=None, max_length=64)


class AgentResumeRequest(BaseModel):
    """人工确认回执：thread_id 必须是被暂停的那个会话。"""

    thread_id: str = Field(..., min_length=1, max_length=64)
    approved: bool = Field(..., description="true=批准执行，false=拒绝并作废")


class MemorySetRequest(BaseModel):
    key: str = Field(..., min_length=1, max_length=40)
    value: str = Field(..., min_length=1, max_length=200)


# ---------------------------------------------------------------- 页面
@app.get("/", include_in_schema=False)
def index():
    page = WEB_DIR / "index.html"
    if not page.exists():
        return Response(
            "<h1>Retail Insight BI</h1><p>前端资源未找到，请确认 web/ 目录。</p>",
            media_type="text/html; charset=utf-8",
        )
    return FileResponse(
        page,
        media_type="text/html; charset=utf-8",
        # 首页同样不允许「本地缓存直接用」：入口页变旧，里面引用的还是旧 JS
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


# ---------------------------------------------------------------- 元信息
@app.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "mode": settings.mode,
        "generator": service.runtime.generator.name,
        "tables": sorted(service.runtime.allowed_tables),
        "schema_documents": len(service.runtime.schema),
        "dataset": service.active_dataset,
        "agent_mode": settings.agent_mode,
        "rag_backend": service.runtime.schema.backend,
        "llm_in_use": settings.mode == "live",
        "embedding_in_use": (
            service.runtime.schema.backend["embedding"]["backend"] == "openai"
        ),
        "active_path": (
            "react" if settings.agent_mode == "react"
            and service.agent_status()["available"] else "workflow"
        ),
        "react_available": service.agent_status()["available"],
        "version": app.version,
    }


@app.get("/config")
def config() -> dict:
    return {"settings": service.config_view(), "auth": guard.status()}


# ---------------------------------------------------------------- 问答
@app.post("/query", dependencies=[Depends(require_api_key)])
def query(req: QueryRequest) -> dict:
    result = service.ask(req.question, thread_id=req.thread_id, use_cache=req.use_cache)
    if not req.show_sql:
        result["sql"] = None
    return result


@app.post("/chat/stream", dependencies=[Depends(require_api_key)])
def chat_stream(req: StreamRequest):
    """节点级 SSE：每个 LangGraph 节点完成就推一帧，最后一帧带完整结果。"""

    def generate():
        try:
            for event in service.stream(req.question, thread_id=req.thread_id):
                yield sse(event)
        except Exception as exc:  # 保证流不会静默断掉
            yield sse({"event": "error", "message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        generate(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/result/{trace_id}")
def result_of(trace_id: str) -> dict:
    data = service.result_of(trace_id)
    if data is None:
        raise HTTPException(status_code=404, detail="该查询记录不存在")
    return data


# ---------------------------------------------------------------- 浏览类
@app.get("/history")
def history(limit: int = Query(20, ge=1, le=100)) -> dict:
    return {"items": service.history(limit)}


@app.get("/schema")
def schema() -> dict:
    return service.schema()


@app.get("/catalog")
def catalog(keyword: str = Query("", max_length=60)) -> dict:
    return service.catalog_view(keyword)


@app.get("/metrics")
def metrics() -> dict:
    return service.metrics()


@app.get("/cache")
def cache_view() -> dict:
    return service.cache_view()


@app.delete("/cache")
def cache_clear() -> dict:
    service.cache.clear()
    return {"cleared": True, "stats": service.cache.stats()}


@app.get("/audit")
def audit_view(
    limit: int = Query(50, ge=1, le=200),
    status: str | None = Query(None, pattern="^(ok|blocked)$"),
) -> dict:
    return service.audit_view(limit, status)


@app.get("/conversations")
def conversations() -> dict:
    return {"items": service.conversations.threads()}


@app.get("/conversation/{thread_id}")
def conversation(thread_id: str) -> dict:
    return service.conversation_view(thread_id)


@app.delete("/conversation/{thread_id}")
def conversation_clear(thread_id: str) -> dict:
    service.conversations.clear(thread_id)
    return {"cleared": True, "thread_id": thread_id}


# ---------------------------------------------------------------- 评测与导出
@app.post("/evaluate")
def run_evaluate(k: int | None = Query(None, ge=1, le=50)) -> dict:
    # 不传 k 就用当前检索粒度的默认值（table 级是选表数，doc 级是文档数）
    return service.evaluate(k=k)


@app.get("/benchmark")
def benchmark(k: int = Query(4, ge=1, le=10)) -> dict:
    return service.benchmark_view(k=k)


@app.get("/export/{trace_id}")
def export_csv(trace_id: str):
    payload = service.export_csv(trace_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="该查询记录不存在")
    filename, content = payload
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------- 数据集管理
@app.get("/datasets")
def datasets_list() -> dict:
    return service.datasets_view()


@app.post("/datasets", dependencies=[Depends(require_api_key)])
def datasets_import(req: DatasetImportRequest) -> dict:
    try:
        return service.import_dataset(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/datasets/test-connection", dependencies=[Depends(require_api_key)])
def datasets_test_connection(req: DatabaseConnectRequest) -> dict:
    """连接自检：只连一次，回报版本、表数量、账号是否只读，不注册数据集。"""
    try:
        return service.test_connection(req.model_dump())
    except Exception as exc:
        raise HTTPException(
            status_code=400, detail=f"连接失败：{type(exc).__name__}: {exc}"
        ) from exc


@app.post("/datasets/connect", dependencies=[Depends(require_api_key)])
def datasets_connect(req: DatabaseConnectRequest) -> dict:
    """把已有数据库注册为数据集并切换过去（不搬数据，只登记连接）。"""
    try:
        return service.connect_database(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=f"连接失败：{type(exc).__name__}: {exc}"
        ) from exc


@app.get("/datasets/{dataset_id}")
def datasets_detail(dataset_id: str) -> dict:
    data = service.dataset_detail(dataset_id)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.post("/datasets/{dataset_id}/activate", dependencies=[Depends(require_api_key)])
def datasets_activate(dataset_id: str) -> dict:
    data = service.activate_dataset(dataset_id)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.delete("/datasets/{dataset_id}", dependencies=[Depends(require_api_key)])
def datasets_delete(dataset_id: str) -> dict:
    return service.delete_dataset(dataset_id)


@app.post("/datasets/{dataset_id}/notes", dependencies=[Depends(require_api_key)])
def datasets_notes(dataset_id: str, req: NotesRequest) -> dict:
    data = service.update_notes(dataset_id, req.notes)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.get("/datasets/{dataset_id}/knowledge")
def datasets_knowledge(dataset_id: str) -> dict:
    """看某个数据集当前用的是哪份规则文档（专属 / 无 / 全局兜底）。"""
    data = service.dataset_knowledge(dataset_id)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.post("/datasets/{dataset_id}/knowledge", dependencies=[Depends(require_api_key)])
def datasets_knowledge_update(dataset_id: str, req: KnowledgeRequest) -> dict:
    """不用前端也能上传：curl 把 markdown 文本 POST 上来即可，写完立刻生效。"""
    data = service.update_knowledge(dataset_id, req.text)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.get("/reference")
def reference_document() -> dict:
    """外部参考：返回实际生效的主题表 + 来源 + 路径（内置兜底时 using_builtin=True）。"""
    return service.reference_document()


@app.post("/reference", dependencies=[Depends(require_api_key)])
def reference_update(req: ReferenceRequest) -> dict:
    """保存外部参考。写盘后工具层下一次调用就读到新值，不用重启。"""
    try:
        return service.update_reference(req.model_dump())
    except ValueError as exc:
        # 校验失败给 400 而不是 500：这是「你填的内容不合规」，不是系统故障
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/datasets/{dataset_id}/relations")
def datasets_relations(dataset_id: str) -> dict:
    try:
        text = service.datasets.relation_text(dataset_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return {"dataset": dataset_id, "text": text}


@app.post("/datasets/{dataset_id}/relations", dependencies=[Depends(require_api_key)])
def datasets_relations_save(dataset_id: str, req: RelationsRequest) -> dict:
    data = service.update_relations(dataset_id, req.text)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


@app.get("/datasets/{dataset_id}/ddl")
def datasets_ddl(dataset_id: str) -> dict:
    try:
        text = service.datasets.ddl_text(dataset_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return {"dataset": dataset_id, "text": text}


@app.post("/datasets/{dataset_id}/ddl", dependencies=[Depends(require_api_key)])
def datasets_ddl_save(dataset_id: str, req: DdlRequest) -> dict:
    data = service.update_ddl(dataset_id, req.text)
    if data is None:
        raise HTTPException(status_code=404, detail="数据集不存在")
    return data


# ---------------------------------------------------------------- RAG / Agent
@app.get("/rag")
def rag_view() -> dict:
    return service.rag_view()


@app.post("/evaluate/embeddings")
def evaluate_embeddings(k: int = Query(4, ge=1, le=10)) -> dict:
    return service.evaluate_embeddings(k=k)


@app.get("/agent/status")
def agent_status() -> dict:
    return service.agent_status()


@app.post("/agent/chat", dependencies=[Depends(require_api_key)])
def agent_chat(req: AgentChatRequest) -> dict:
    return service.agent_chat(req.question, req.thread_id)


@app.post("/agent/resume", dependencies=[Depends(require_api_key)])
def agent_resume(req: AgentResumeRequest) -> dict:
    """人工确认：批准 / 拒绝一个被暂停的变更动作，并继续对话。"""
    return service.agent_resume(req.thread_id, req.approved)


@app.get("/agent/pending")
def agent_pending(thread_id: str | None = Query(None, max_length=64)) -> dict:
    return service.pending_approvals(thread_id)


@app.post("/evaluate/agent")
def evaluate_agent() -> dict:
    """Agent 轨迹评测：工具选择准确率 / 平均轮次 / 无效调用率。"""
    return service.agent_evaluate()


# ---------------------------------------------------------------- 长期记忆
@app.get("/memory/{thread_id}")
def memory_view(thread_id: str) -> dict:
    return service.memory_view(thread_id)


@app.post("/memory/{thread_id}", dependencies=[Depends(require_api_key)])
def memory_set(thread_id: str, req: MemorySetRequest) -> dict:
    try:
        return service.set_memory(thread_id, req.key, req.value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/openapi-summary", include_in_schema=False)
def openapi_summary() -> dict:
    """前端「API 速查」面板用，避免在浏览器里翻 /docs。"""
    return {
        "endpoints": [
            {"method": r.methods and sorted(r.methods)[0], "path": r.path, "name": r.name}
            for r in app.routes
            if getattr(r, "path", "").startswith("/") and not r.path.startswith("/static")
            and r.path not in ("/openapi.json", "/docs", "/redoc")
        ],
        "total": len(app.routes),
        "spec": "/openapi.json",
    }
