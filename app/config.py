# -*- coding: utf-8 -*-
"""集中配置：全部来自环境变量，密钥不写死在代码里。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
# 统一加载项目根的 .env：PyCharm 运行 run.py、命令行 uvicorn、demo、pytest 都走同一份
# 配置。override=False = shell / PyCharm 里显式设置的环境变量优先级更高。
load_dotenv(ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    # offline：规则式离线 SQL 生成，不联网、不需要任何密钥；live：接 OpenAI 兼容端点
    mode: str = os.getenv("BI_MODE", "offline").lower()
    model: str = os.getenv("OPENAI_MODEL", "deepseek-chat")
    base_url: str | None = os.getenv("OPENAI_BASE_URL") or None
    api_key: str | None = os.getenv("OPENAI_API_KEY") or None

    # 数据
    db_path: Path = Path(os.getenv("BI_DB_PATH", str(ROOT / "data" / "retail.db")))
    history_path: Path = Path(os.getenv("BI_HISTORY_PATH", str(ROOT / "data" / "history.db")))
    schema_notes: Path = Path(os.getenv("BI_SCHEMA_NOTES", str(ROOT / "data" / "schema_notes.md")))

    # 检索与执行
    top_k: int = int(os.getenv("SCHEMA_TOP_K", "4"))
    embedding_dim: int = int(os.getenv("EMBEDDING_DIM", "256"))
    row_limit: int = int(os.getenv("ROW_LIMIT", "200"))
    query_timeout: float = float(os.getenv("QUERY_TIMEOUT", "3.0"))

    # RAG：可切换 embedding 与向量库后端
    # hash   = 本地哈希向量（零 Key、可复现）；openai = 百炼 / Ollama 语义向量
    embedding_backend: str = os.getenv("BI_EMBEDDING_BACKEND", "hash").lower()
    embedding_model: str = os.getenv("BI_EMBEDDING_MODEL", "text-embedding-v3")
    embedding_base_url: str | None = os.getenv("BI_EMBEDDING_BASE_URL") or None
    embedding_api_key: str | None = os.getenv("BI_EMBEDDING_API_KEY") or None
    # 百炼 text-embedding-v3 单次请求最多 10 条文本；Ollama / vLLM 可自行调大
    embedding_batch_size: int = int(os.getenv("BI_EMBEDDING_BATCH_SIZE", "10"))
    # sqlite = 持久化向量库（自研 VectorStore，零额外依赖）
    # memory = LangChain InMemoryVectorStore（仅测试 / 演示，不落盘）
    # chroma = chromadb 适配（需 pip install langchain-chroma；带重依赖与遥测，默认不装）
    vector_backend: str = os.getenv("BI_VECTOR_BACKEND", "sqlite").lower()
    vector_path: Path = Path(os.getenv("BI_VECTOR_PATH", str(ROOT / "data" / "vectors.db")))
    # 检索策略：hybrid = BM25 + 向量（RRF 融合）；vector = 纯向量（对比 / 回退）
    retrieval: str = os.getenv("BI_RETRIEVAL", "hybrid").lower()
    rrf_k: int = int(os.getenv("BI_RRF_K", "60"))
    # 检索粒度：
    # table = 先在「一表一篇」的结构文档上选表，再把这些表的结构/取值/关系/口径全部展开
    #         （表多时唯一可行的做法：千张表的 schema 有几十万字，按段取 top_k 怎么调都不够）
    # doc   = 旧的文档级检索，直接按相似度取前 top_k 段（表少时更省，留作对照与回退）
    retrieval_level: str = os.getenv("BI_RETRIEVAL_LEVEL", "table").lower()
    # 表级检索最多选几张表；一次查询极少涉及超过四五张表，15 是给错判留的余量
    table_k: int = int(os.getenv("SCHEMA_TABLE_K", "15"))
    # 拼进提示词的总字数预算：15 张表的字段 + 口径大约就是这个量级，再多要挤占问题与输出
    context_chars: int = int(os.getenv("SCHEMA_CONTEXT_CHARS", "8000"))

    # 表关系的外部证据：
    # - 人工声明 / 建表语句放在口径文件同目录（relations.md / schema.sql），不改配置
    # - 日志统计从审计库里「跑成功过」的 SQL 里数 JOIN 字段对，min_support 是采信门槛
    #   门槛的意义：只出现一两次的多半是笔误或试错，统计上不可靠
    relation_log_mining: bool = os.getenv("BI_RELATION_LOG_MINING", "1").lower() in ("1", "true", "yes")
    relation_log_min_support: int = int(os.getenv("BI_RELATION_LOG_MIN_SUPPORT", "2"))

    # Agent：自纠错回环 + ReAct 工具调用
    agent_mode: str = os.getenv("BI_AGENT_MODE", "workflow").lower()
    max_retries: int = int(os.getenv("BI_MAX_RETRIES", "2"))
    # 长期记忆：偏好与历史摘要落在单个 JSON 里，跨进程可读、便于排查
    memory_path: Path = Path(os.getenv("BI_MEMORY_PATH", str(ROOT / "data" / "memory.json")))
    # 压缩前的保留轮数：更早的对话压成一行摘要，避免上下文无限增长
    memory_keep_turns: int = int(os.getenv("BI_MEMORY_KEEP_TURNS", "4"))
    # 业务知识库（规则/FAQ），与「表结构口径」分开放：前者讲怎么算，后者讲有什么
    # 知识库按数据集隔离：目录下 <数据集id>.md 是专属规则，faq.md 是全局兜底
    # 隔离的原因：口径绝对不能跨库（amount 在采购库可能是含税价），规则可以跨库但要标来源
    knowledge_path: Path = Path(
        os.getenv("BI_KNOWLEDGE_PATH", str(ROOT / "data" / "knowledge" / "faq.md"))
    )
    knowledge_dir: Path = Path(
        os.getenv("BI_KNOWLEDGE_DIR", str(ROOT / "data" / "knowledge"))
    )
    # 外部参考（汇率/单位/节假日/税率）：从代码常量挪到文件，带来源与更新日期
    # 文件不存在或解析失败时回退内置默认值，不会因为一个坏 JSON 让工具整体挂掉
    reference_path: Path = Path(
        os.getenv("BI_REFERENCE_PATH", str(ROOT / "data" / "reference.json"))
    )
    # 人工确认：变更类动作先登记为待确认提案，用户批准后才真的写
    hitl_enabled: bool = os.getenv("BI_HITL_ENABLED", "1").lower() in ("1", "true", "yes")
    approval_path: Path = Path(
        os.getenv("BI_APPROVAL_PATH", str(ROOT / "data" / "approvals.json"))
    )

    # 数据集：导入 / 切换 / 口径文档
    datasets_dir: Path = Path(os.getenv("BI_DATASETS_DIR", str(ROOT / "data" / "datasets")))
    max_upload_rows: int = int(os.getenv("BI_MAX_UPLOAD_ROWS", "5000"))

    # 前端 / 会话 / 缓存 / 审计
    web_dir: Path = Path(os.getenv("BI_WEB_DIR", str(ROOT / "web")))
    audit_path: Path = Path(os.getenv("BI_AUDIT_PATH", str(ROOT / "data" / "audit.db")))
    cache_ttl: float = float(os.getenv("BI_CACHE_TTL", "60"))
    cache_size: int = int(os.getenv("BI_CACHE_SIZE", "128"))
    max_turns: int = int(os.getenv("BI_MAX_TURNS", "20"))
    auth_enabled: bool = os.getenv("BI_AUTH_ENABLED", "0").lower() in ("1", "true", "yes")
    auth_key: str | None = os.getenv("BI_API_KEY") or None


settings = Settings()

# 可观测性开关：配了 LANGSMITH_API_KEY + LANGSMITH_TRACING 才真正上报；
# 配了 BI_TRACE_LOG 就只写本地 JSONL。都没配就完全不记录（默认）。
# 放在这里是因为所有入口都会先 import 本模块，能保证在第一次调用模型之前生效；
# 观测本身出问题绝不能拦住启动，所以整段兜异常。
try:
    from .observability import setup as _setup_observability

    _setup_observability()
except Exception:  # pragma: no cover - 观测是旁路，失败即静默关闭
    pass
