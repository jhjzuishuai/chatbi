# -*- coding: utf-8 -*-
"""持久化向量库：自研 SQLiteVectorStore，实现 LangChain 标准 VectorStore 接口。

为什么自己写而不是直接上 Chroma/Milvus：
- 项目要求零外部服务、零新依赖、所有产物留在项目目录内；
- 索引规模只有几十条 schema 文档，暴力余弦足够，ANN（HNSW/IVF）是过度工程；
- 但「索引不持久、不能增量、不能按数据集隔离」确实是短板，所以补这一层。

它和 InMemoryVectorStore 实现同一个接口，SchemaStore 只依赖接口；
切后端只改 build_vectorstore() 一处。要上生产换成 Chroma/Milvus，
替换的也是这一处，检索/评测/图编排代码一行都不用动。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterable

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores import VectorStore

_DDL = """
CREATE TABLE IF NOT EXISTS vectors (
    namespace TEXT NOT NULL,
    doc_id    TEXT NOT NULL,
    text      TEXT NOT NULL,
    metadata  TEXT NOT NULL,
    vec       TEXT NOT NULL,
    PRIMARY KEY (namespace, doc_id)
);
CREATE INDEX IF NOT EXISTS idx_vectors_ns ON vectors(namespace);
"""


def _cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度：对未归一化的语义向量也正确（分母补上模长）。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / ((na ** 0.5) * (nb ** 0.5))


class SQLiteVectorStore(VectorStore):
    """把向量与文档存进 SQLite，按 namespace 隔离不同数据集。"""

    def __init__(self, path: str | Path, embeddings: Embeddings, namespace: str = "default"):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._embeddings = embeddings
        self.namespace = namespace
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.executescript(_DDL)
        self._conn.commit()

    @property
    def embeddings(self) -> Embeddings:
        return self._embeddings

    def add_texts(
        self,
        texts: Iterable[str],
        metadatas: list[dict] | None = None,
        ids: list[str] | None = None,
        **kwargs: Any,
    ) -> list[str]:
        namespace = kwargs.get("namespace", self.namespace)
        items = list(texts)
        vectors = self._embeddings.embed_documents(items)
        metas = metadatas or [{} for _ in items]
        doc_ids = ids or [uuid.uuid4().hex for _ in items]
        self._conn.executemany(
            "INSERT OR REPLACE INTO vectors (namespace, doc_id, text, metadata, vec) "
            "VALUES (?,?,?,?,?)",
            [
                (namespace, did, text, json.dumps(meta or {}, ensure_ascii=False),
                 json.dumps(vec, ensure_ascii=False))
                for did, text, meta, vec in zip(doc_ids, items, metas, vectors)
            ],
        )
        self._conn.commit()
        return doc_ids

    def similarity_search(self, query: str, k: int = 4, **kwargs: Any) -> list[Document]:
        namespace = kwargs.get("namespace", self.namespace)
        qvec = self._embeddings.embed_query(query)
        rows = self._conn.execute(
            "SELECT text, metadata, vec FROM vectors WHERE namespace=?", (namespace,)
        ).fetchall()
        scored = []
        for text, meta, raw in rows:
            try:
                vec = json.loads(raw)
                metadata = json.loads(meta)
            except (ValueError, TypeError):
                continue
            scored.append((_cosine(qvec, vec), text, metadata))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            Document(page_content=text, metadata=metadata)
            for _, text, metadata in scored[:k]
        ]

    def similarity_search_with_score(self, query: str, k: int = 4, **kwargs: Any):
        """评测用：连分数一起返回，便于分析召回质量。"""
        namespace = kwargs.get("namespace", self.namespace)
        qvec = self._embeddings.embed_query(query)
        rows = self._conn.execute(
            "SELECT text, metadata, vec FROM vectors WHERE namespace=?", (namespace,)
        ).fetchall()
        scored = []
        for text, meta, raw in rows:
            try:
                scored.append((_cosine(qvec, json.loads(raw)), text, json.loads(meta)))
            except (ValueError, TypeError):
                continue
        scored.sort(key=lambda x: x[0], reverse=True)
        return [(Document(page_content=t, metadata=m), s) for s, t, m in scored[:k]]

    def delete_namespace(self, namespace: str | None = None) -> int:
        ns = namespace or self.namespace
        cur = self._conn.execute("DELETE FROM vectors WHERE namespace=?", (ns,))
        self._conn.commit()
        return cur.rowcount

    def count(self, namespace: str | None = None) -> int:
        ns = namespace or self.namespace
        return self._conn.execute(
            "SELECT COUNT(*) FROM vectors WHERE namespace=?", (ns,)
        ).fetchone()[0]

    def namespaces(self) -> list[str]:
        return [r[0] for r in self._conn.execute(
            "SELECT DISTINCT namespace FROM vectors ORDER BY namespace"
        ).fetchall()]

    @classmethod
    def from_texts(
        cls,
        texts: list[str],
        embedding: Embeddings,
        metadatas: list[dict] | None = None,
        **kwargs: Any,
    ) -> "SQLiteVectorStore":
        path = kwargs.pop("path", "data/vectors.db")
        namespace = kwargs.pop("namespace", "default")
        store = cls(path, embedding, namespace=namespace)
        store.add_texts(texts, metadatas, **kwargs)
        return store

    def close(self) -> None:
        self._conn.close()


def build_vectorstore(settings, embeddings: Embeddings, namespace: str) -> tuple[VectorStore, dict]:
    """按配置选后端；返回 (store, 元信息)。两种后端接口完全一致。"""
    backend = (getattr(settings, "vector_backend", "sqlite") or "sqlite").lower()

    if backend == "memory":
        from langchain_core.vectorstores import InMemoryVectorStore

        return InMemoryVectorStore(embeddings), {
            "backend": "memory",
            "persistent": False,
            "path": None,
            "namespace": namespace,
        }

    if backend == "chroma":
        return _build_chroma(settings, embeddings, namespace)

    # 未安装的后端名（如拼错）也落回 sqlite，不静默失败：元信息里写明 requested
    store = SQLiteVectorStore(settings.vector_path, embeddings, namespace=namespace)
    meta = {
        "backend": "sqlite",
        "persistent": True,
        "path": str(settings.vector_path),
        "namespace": namespace,
    }
    if backend != "sqlite":
        meta["requested"] = backend
        meta["fallback_reason"] = f"未知的 BI_VECTOR_BACKEND={backend}，已回退到 sqlite 后端"
    return store, meta


# ----------------------------------------------------------------- chroma 适配

_COLLECTION_SAFE = re.compile(r"[^a-zA-Z0-9_-]")


def _collection_name(namespace: str) -> str:
    """chroma 要求 collection 名 3~63 位、只含 [a-zA-Z0-9_-]，且首尾必须是字母数字。

    数据集 id 是哈希串、库名是表名，通常都合法；但用户可能导入中文库名，
    统一转义，避免建集合时才报 400。全被转义掉时用哈希兜底，保证不同库不撞名。
    """
    safe = _COLLECTION_SAFE.sub("_", namespace)[:60].strip("_-")
    if len(safe) < 3:
        if not safe:
            return "ns_" + hashlib.md5(namespace.encode("utf-8")).hexdigest()[:10]
        safe = f"ns_{safe}"
    return safe


class _ChromaStore(VectorStore):
    """chromadb 的薄适配层：补上项目依赖的「一个 namespace 一个集合」语义。

    只实现项目实际调用的四个方法，其余（add_documents 等）交给基类和 __getattr__
    委托给 chroma 本体，避免重复实现整个 VectorStore 接口。
    """

    def __init__(self, inner: Any, collection: str, persist_dir: Path) -> None:
        self._inner = inner
        self.collection = collection
        self.persist_dir = persist_dir

    def __getattr__(self, name: str) -> Any:
        # 下划线开头的属性不走委托，否则 self._inner 未赋值时会无限递归
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    @property
    def embeddings(self) -> Embeddings:
        return self._inner.embeddings

    def add_texts(
        self,
        texts: Iterable[str],
        metadatas: list[dict] | None = None,
        ids: list[str] | None = None,
        **kwargs: Any,
    ) -> list[str]:
        return self._inner.add_texts(list(texts), metadatas=metadatas, ids=ids)

    def similarity_search(self, query: str, k: int = 4, **kwargs: Any):
        return self._inner.similarity_search(query, k=k)

    def similarity_search_with_score(self, query: str, k: int = 4, **kwargs: Any):
        return self._inner.similarity_search_with_score(query, k=k)

    @classmethod
    def from_texts(
        cls,
        texts: list[str],
        embedding: Embeddings,
        metadatas: list[dict] | None = None,
        **kwargs: Any,
    ) -> "_ChromaStore":
        """langchain-core 1.x 把 from_texts 列为抽象方法，不实现就无法实例化。

        项目自身走 build_vectorstore 构造，不会调用这里；补上是为了满足接口，
        顺带让这个适配层能被外部按标准 VectorStore 用法直接创建。
        """
        from langchain_chroma import Chroma

        collection = _collection_name(
            kwargs.pop("collection", kwargs.pop("namespace", "default"))
        )
        persist_dir = Path(kwargs.pop("persist_dir", "data/chroma"))
        persist_dir.mkdir(parents=True, exist_ok=True)
        inner = Chroma(
            collection_name=collection,
            embedding_function=embedding,
            persist_directory=str(persist_dir),
        )
        store = cls(inner, collection, persist_dir)
        store.add_texts(texts, metadatas)
        return store

    def delete_namespace(self, namespace: str | None = None) -> int:
        """重建索引前清空当前集合；chroma 没有 namespace 概念，集合即隔离单位。"""
        before = self.count()
        try:
            self._inner.reset_collection()
        except AttributeError:      # 老版本 chroma 没有 reset_collection
            self._inner.delete_collection()
        return before

    def count(self, namespace: str | None = None) -> int:
        try:
            return int(self._inner._collection.count())
        except Exception:
            return 0

    def namespaces(self) -> list[str]:
        return [self.collection]


def _build_chroma(settings, embeddings: Embeddings, namespace: str) -> tuple[VectorStore, dict]:
    """接 chromadb。默认不装：它带 onnxruntime / grpcio 等重依赖且默认上报遥测。

    没装时抛带安装命令的 RuntimeError，而不是让调用方去猜 ModuleNotFoundError。
    """
    try:
        from langchain_chroma import Chroma
    except ModuleNotFoundError:
        try:
            from langchain_community.vectorstores import Chroma  # 旧包路径兜底
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "BI_VECTOR_BACKEND=chroma 需要先安装适配包：pip install langchain-chroma；"
                "不想装就把 BI_VECTOR_BACKEND 改回 sqlite（默认后端，零额外依赖）。"
            ) from exc

    persist_dir = Path(getattr(settings, "vector_path", "data/vectors.db")).parent / "chroma"
    persist_dir.mkdir(parents=True, exist_ok=True)
    collection = _collection_name(namespace)
    inner = Chroma(
        collection_name=collection,
        embedding_function=embeddings,
        persist_directory=str(persist_dir),
    )
    store = _ChromaStore(inner, collection, persist_dir)
    return store, {
        "backend": "chroma",
        "persistent": True,
        "path": str(persist_dir),
        "namespace": collection,
        "collection": collection,
    }
