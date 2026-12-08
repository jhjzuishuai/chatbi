# -*- coding: utf-8 -*-
"""Embedding 层：两种实现都遵守 LangChain 的 Embeddings 接口，可一行切换。

- HashEmbeddings：feature hashing，零 Key、零网络、可复现（offline 默认）。
  中英混合分词（英文词 + 中文单字 + bigram）后做两次哈希投影，L2 归一化。
  它不是语义 embedding，同义表达泛化弱——这是为了 CI / 断网演示做的取舍。
- OpenAICompatEmbeddings：接任意 OpenAI 兼容的 /v1/embeddings 端点
  （阿里云百炼 text-embedding-v3、Ollama bge-m3、vLLM 等），才是真语义向量。
  这里还负责适配第三方 API 的批量上限，见下方类注释。

面试要点：换 embedding 只需替换传给 VectorStore 的这一个对象，
SchemaStore / 评测 / 检索代码完全不用改，因为依赖的是接口不是实现。
"""
from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from langchain_core.embeddings import Embeddings

_WORD = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")

# 阿里云百炼 text-embedding-v3 单次请求的文本条数上限。
# 超出会返回 400：InternalError.Algo.InvalidParameter: Value error,
# batch size is invalid, it should not be larger than 10.: input.contents
DEFAULT_MAX_BATCH_SIZE = 10


def tokenize(text: str) -> list[str]:
    """中英混合分词：英文词 + 中文单字 + 中文二元组。"""
    lower = text.lower()
    tokens = _WORD.findall(lower)
    chars = [c for c in lower if "\u4e00" <= c <= "\u9fff"]
    tokens.extend("".join(chars[i : i + 2]) for i in range(len(chars) - 1))
    return tokens


class HashEmbeddings(Embeddings):
    """实现 LangChain Embeddings 接口的 feature hashing 向量。"""

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    def _encode(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in tokenize(text):
            h = int(hashlib.md5(token.encode("utf-8")).hexdigest()[:8], 16)
            vec[h % self.dim] += 1.0
            vec[(h >> 8) % self.dim] += 0.5
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._encode(text)


class OpenAICompatEmbeddings(Embeddings):
    """薄封装：把百炼 / Ollama 的语义向量接到标准 Embeddings 接口上。

    为什么要自己切批：
      OpenAI 官方端点一次可以收上千条文本，所以 LangChain 的
      OpenAIEmbeddings.chunk_size 默认 1000；但百炼 text-embedding-v3
      按「条数」限制单次最多 10 条。建索引时 SchemaStore 会一次性
      add_documents(16 条 schema)，直接透传就会 400。
      适配层在这里按 batch_size 切批，保证任何上游调用路径
      （add_documents / add_texts / 直接 embed_documents）都满足限制；
      同时把 chunk_size 也压到同一数值，作为底层双保险。
      换成没有该限制的端点（Ollama / vLLM）时，把批大小调大即可。
    """

    def __init__(
        self,
        model: str,
        base_url: str | None,
        api_key: str | None,
        batch_size: int = DEFAULT_MAX_BATCH_SIZE,
    ) -> None:
        from langchain_openai import OpenAIEmbeddings

        # 非法值（0 / 负数 / None）一律兜底到默认上限，避免 range() step=0 崩溃
        try:
            size = int(batch_size)
        except (TypeError, ValueError):
            size = DEFAULT_MAX_BATCH_SIZE
        self.batch_size = max(1, min(size, DEFAULT_MAX_BATCH_SIZE * 100))
        kwargs: dict[str, Any] = {
            "model": model,
            "check_embedding_ctx_length": False,
            "chunk_size": self.batch_size,
        }
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key
        self._impl = OpenAIEmbeddings(**kwargs)
        self.model = model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """按批次调用语义向量端点，返回顺序与输入严格一一对应。"""
        if not texts:
            return []
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            out.extend(self._impl.embed_documents(batch))
        return out

    def embed_query(self, text: str) -> list[float]:
        # 单条查询，天然不会触发批量上限
        return self._impl.embed_query(text)


def build_embeddings(settings) -> tuple[Embeddings, dict]:
    """按配置返回 (embedding 实现, 元信息)。

    只有真的填了百炼 Key 才会发网络请求；没填时诚实降级为本地哈希向量，
    并在元信息里写明 fallback_reason —— 「配了 openai」不会变成静默的假配置。
    """
    batch_size = getattr(settings, "embedding_batch_size", DEFAULT_MAX_BATCH_SIZE)
    if settings.embedding_backend == "openai":
        if not settings.embedding_api_key:
            impl_hash = HashEmbeddings(settings.embedding_dim)
            return impl_hash, {
                "backend": "hash",
                "model": f"feature-hashing-{settings.embedding_dim}d",
                "semantic": False,
                "dim": settings.embedding_dim,
                "base_url": None,
                "batch_size": None,
                "fallback_reason": (
                    "BI_EMBEDDING_API_KEY 未填写，已降级为本地哈希向量；"
                    "填入阿里云百炼 Key 后即自动启用 text-embedding-v3 语义向量"
                ),
            }
        impl: Embeddings = OpenAICompatEmbeddings(
            settings.embedding_model,
            settings.embedding_base_url,
            settings.embedding_api_key,
            batch_size=batch_size,
        )
        return impl, {
            "backend": "openai",
            "model": settings.embedding_model,
            "semantic": True,
            "dim": "model-defined",
            "base_url": settings.embedding_base_url or "default",
            "batch_size": impl.batch_size,
        }
    impl = HashEmbeddings(settings.embedding_dim)
    return impl, {
        "backend": "hash",
        "model": f"feature-hashing-{settings.embedding_dim}d",
        "semantic": False,
        "dim": settings.embedding_dim,
        "base_url": None,
        "batch_size": None,
    }
