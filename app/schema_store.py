# -*- coding: utf-8 -*-
"""Schema RAG：只索引表结构与业务口径，不索引业务数据行。

上游把数据库每一行转成文本塞进 Chroma，数据一多索引就爆炸，且把业务数据
暴露给向量库。本模块改为只索引「表结构 + 字段注释 + 指标口径」，索引大小
与数据量无关，也回答得了「GMV 怎么算」这类口径问题。

检索走标准 LangChain 接口（Embeddings + VectorStore），后端可切换：
- hash + InMemoryVectorStore：零 Key、断网可复现
- 语义 embedding + SQLiteVectorStore：持久化、按数据集隔离、可增量重建
换后端只改 build_schema_store()，检索与评测代码不动。
"""
from __future__ import annotations

import re
from pathlib import Path

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.vectorstores import InMemoryVectorStore, VectorStore

from .bm25 import BM25Index, rrf_fuse
from .datasource import Relation, SQLiteSource
from .db import readonly_connection
from .embeddings import HashEmbeddings, build_embeddings, tokenize  # noqa: F401  (向后兼容导出)

__all__ = [
    "HashEmbeddings", "tokenize", "SchemaStore", "build_schema_store",
]

# 口径文档里可能出现的表名（库为空时的兜底）
_KNOWN_TABLES = ("orders", "order_items", "products", "customers", "stores")

# 口径块的归属声明：「涉及表：orders、order_items」。
# 人工写口径时顺手标一行，比让程序去文字里碰「有没有出现表名」可靠得多——
# 后者遇到换了库、旧口径还在的情况，会把对不上的口径随手挂到第一张表上。
_TABLE_DECL = re.compile(r"涉及表\s*[:：]\s*([^\n]*)")
_DECL_SPLIT = re.compile(r"[、,，;；/\s]+")


def parse_declared_tables(block: str, known: set[str]) -> tuple[list[str], bool]:
    """解析口径块声明的表名。

    返回 (命中的表, 是否有声明)：
    - 有声明且能在当前库里对上 → 那些表
    - 有声明但对不上       → ([], True)，调用方应视为过期口径直接丢弃
    - 没声明               → ([], False)，调用方退回字面匹配
    """
    m = _TABLE_DECL.search(block)
    if not m:
        return [], False
    raw = m.group(1).strip().rstrip("。.;；")
    cand = [t for t in _DECL_SPLIT.split(raw) if t]
    return [t for t in cand if t in known], True


class SchemaStore:
    """对外只暴露 retrieve / context / tables / rebuild，屏蔽向量库细节。"""

    def __init__(
        self,
        db_path: str | Path | None = None,
        notes_path: str | Path | None = None,
        dim: int = 256,
        top_k: int = 4,
        embeddings: Embeddings | None = None,
        vectorstore: VectorStore | None = None,
        namespace: str = "default",
        backend: dict | None = None,
        source=None,
        retrieval: str = "hybrid",
        rrf_k: int = 60,
        level: str = "doc",
        table_k: int = 15,
        context_chars: int = 8000,
        hints_loader=None,
    ) -> None:
        # source 是数据源抽象（SQLite / MySQL）；只给 db_path 时按老路径走，
        # 这样既有的调用与测试不需要任何改动。
        self.source = source or SQLiteSource(db_path, notes_path)
        self.db_path = Path(db_path) if db_path else getattr(self.source, "db_path", None)
        self.notes_path = (
            Path(notes_path) if notes_path
            else getattr(self.source, "notes_path", None)
        )
        self.top_k = top_k
        self.namespace = namespace
        self.embeddings = embeddings or HashEmbeddings(dim)
        self.vectorstore = vectorstore or InMemoryVectorStore(self.embeddings)
        self.backend = backend or {
            "embedding": {"backend": "hash", "model": f"feature-hashing-{dim}d"},
            "vectorstore": {"backend": "memory", "persistent": False},
            "namespace": namespace,
        }
        self.items: list[dict] = []
        self.relations: list[Relation] = []
        # 检索策略：hybrid = 向量 + BM25 两路召回后 RRF 融合；vector = 只走向量。
        # 保留 vector 是为了做 A/B 对比和故障回退，不是「配了不用」的假开关。
        self.retrieval = (retrieval or "hybrid").lower()
        self.rrf_k = max(1, int(rrf_k))
        # 检索粒度：默认 doc（直接构造本类时行为与历史版本一致）；
        # 服务侧走 build_schema_store()，从配置读，默认 table。
        self.level = (level or "doc").lower()
        self.table_k = max(1, int(table_k))
        self.context_chars = max(500, int(context_chars))
        self.stale_notes: list[str] = []
        # 关系的外部证据（人工声明 / 建表语句 / 日志统计）每次重建都重新读一遍：
        # 文件改了、日志多了，重建索引就生效，不需要重启进程。
        self._hints_loader = hints_loader
        self.relation_notes: list[str] = []
        self._bm25: BM25Index | None = None
        # 选表用的结构文档下标
        self._schema_idx: list[int] = []
        self.rebuild()

    # ------------------------------------------------------------ 索引构建
    def _build_items(self, notes_path: str | Path | None) -> list[dict]:
        items: list[dict] = []
        tables = self.source.tables()
        columns = {t: self.source.columns(t) for t in tables}
        self.stale_notes = []
        known = set(tables)

        # 关系探测放在索引构建时做一次：它决定了「谁是1、谁是多」，
        # 既是写进说明书的粒度信息，也是执行后判定金额是否被重复累加的依据。
        hints = None
        if self._hints_loader is not None:
            try:
                hints = self._hints_loader(notes_path)
            except Exception:
                hints = None
        try:
            try:
                relations = self.source.relations(hints)
            except TypeError:
                # 自定义数据源只实现了无参版本：退回「外键 + 命名推断」
                relations = self.source.relations()
        except Exception:
            relations = []
        self.relations = relations
        self.relation_notes = list(getattr(self.source, "skipped_relations", []) or [])
        by_table = self.source.relations_by_table(relations)

        # 值域一次批量采完：每张表一条 SQL、多表并发。
        # 旧写法是「每表每列一条 GROUP BY」，1000 张表约 3000 次往返、串行一分钟以上；
        # 采样失败不阻断索引构建——值域只是增强项，结构文档才是必需项。
        # 这里要的是完整画像而不是「枚举值」：基数高的名称列不列值，但必须留下
        # 「这是名称列、用 LIKE 匹配、查不到就是没有」的声明。
        try:
            sampler = getattr(self.source, "value_profile_many", None)
            if sampler is None:
                all_values = self.source.value_samples_many(tables, columns=columns)
            else:
                all_values = sampler(tables, columns=columns)
        except Exception:
            all_values = {t: {} for t in tables}

        for table in tables:
            values = all_values.get(table) or {}
            items.append(
                {
                    "kind": "schema",
                    "tables": [table],
                    "text": self.source.schema_document(
                        table, columns.get(table, []), by_table.get(table), values
                    ),
                    "scope": "table",
                }
            )
            value_doc = self.source.value_document(table, values)
            if value_doc:
                items.append(
                    {"kind": "values", "tables": [table], "text": value_doc,
                     "scope": "table"}
                )

        relation_doc = self.source.relation_document(relations)
        if relation_doc:
            # tables 留空：它描述的是跨表关系，不该冒充「本次查询用到了所有表」
            items.append(
                {"kind": "relations", "tables": [], "text": relation_doc,
                 "scope": "global"}
            )

        try:
            money_doc = self.source.money_document(self.source.money_fields())
        except Exception:
            money_doc = ""
        if money_doc:
            items.append(
                {"kind": "metrics", "tables": [], "text": money_doc, "scope": "global"}
            )

        if notes_path and Path(notes_path).exists():
            raw = Path(notes_path).read_text(encoding="utf-8").strip()
            for block in re.split(r"\n\s*\n", raw):
                block = block.strip()
                if not block:
                    continue
                declared, has_decl = parse_declared_tables(block, known)
                if has_decl:
                    if not declared:
                        # 口径声明了表，但当前库里一张都没有：这是「换了库、口径没换」。
                        # 丢弃并留痕，绝不挂到别的表上——错口径比没口径危险得多。
                        self.stale_notes.append(block.splitlines()[0][:40])
                        continue
                    hits, scope = declared, "table"
                else:
                    hits = sorted({t for t in tables if t in block})
                    scope = "table" if hits else "global"
                items.append(
                    {"kind": "business", "tables": hits, "text": block, "scope": scope}
                )
        return items

    def _known_tables(self) -> tuple[str, ...]:
        """口径文档的 tables 标注要跟随当前库，不能写死零售五表。"""
        return tuple(self.source.tables()) or _KNOWN_TABLES

    def _clear_namespace(self) -> None:
        """重建前清掉本 namespace 的旧向量；InMemory 后端直接清内部 store。"""
        if hasattr(self.vectorstore, "delete_namespace"):
            self.vectorstore.delete_namespace(self.namespace)
        elif hasattr(self.vectorstore, "store"):
            self.vectorstore.store.clear()

    def rebuild(self, notes_path: str | Path | None = None) -> dict:
        """热重建索引：导入新数据 / 修改口径文档后调用，不需要重启服务。"""
        if notes_path is not None:
            self.notes_path = Path(notes_path)
        self.items = self._build_items(self.notes_path)
        # 关键词索引跟着 items 一起重建：两者必须来自同一批文档，否则 RRF 融合的下标会对不上
        self._bm25 = BM25Index([item["text"] for item in self.items])
        # 选表子集：结构文档的下标，展开时按表名快速定位字段清单
        self._schema_idx = [
            i for i, item in enumerate(self.items) if item.get("kind") == "schema"
        ]
        self._clear_namespace()
        docs = [
            Document(
                page_content=item["text"],
                metadata={"tables": ",".join(item["tables"]), "kind": item["kind"]},
            )
            for item in self.items
        ]
        if docs:
            self.vectorstore.add_documents(docs)
        return {
            "documents": len(self.items),
            "namespace": self.namespace,
            "tables": self.tables,
            "relations": len(self.relations),
            "level": self.level,
            "table_k": self.table_k if self.level == "table" else self.top_k,
            "context_chars": self.context_chars,
            "stale_notes": len(self.stale_notes),
        }

    # ------------------------------------------------------------ 检索
    def retrieve(self, question: str, k: int | None = None) -> list[dict]:
        """按 level 分派检索。

        k 的含义跟着 level 变：table 时是「选几张表」，doc 时是「取几段文档」。
        不传则分别退回 table_k / top_k。
        """
        if self.level == "table" and self.items:
            return self._table_level_retrieve(question, k)
        k = k or self.top_k
        if self.retrieval == "hybrid" and self.items:
            return self._hybrid_retrieve(question, k)
        docs = self.vectorstore.similarity_search(question, k=k)
        return [self._as_doc(d) for d in docs]

    @staticmethod
    def _as_doc(doc, score: float | None = None) -> dict:
        """把 Document 收敛成上层统一使用的 dict。"""
        out = {
            "kind": doc.metadata.get("kind", ""),
            "tables": [t for t in doc.metadata.get("tables", "").split(",") if t],
            "text": doc.page_content,
        }
        if score is not None:
            out["score"] = round(float(score), 6)
        return out

    def _fuse(self, question: str) -> list[tuple[int, float]]:
        """全量排名：向量 + BM25 → RRF，返回 (items 下标, 融合分)，降序。"""
        total = len(self.items)
        # 两路都取全量排序，才能得到真实名次；几十条文档的成本可以忽略
        try:
            vec_docs = self.vectorstore.similarity_search(question, k=total)
        except Exception:
            vec_docs = []          # 向量后端异常不应让整个检索失败，BM25 仍可兜底

        text_to_idx: dict[str, int] = {}
        for i, item in enumerate(self.items):
            text_to_idx.setdefault(item["text"], i)

        vec_order: list[int] = []
        seen: set[int] = set()
        for doc in vec_docs:
            idx = text_to_idx.get(doc.page_content)
            if idx is not None and idx not in seen:
                seen.add(idx)
                vec_order.append(idx)

        kw_order = [idx for idx, _ in self._bm25.search(question, k=total)] if self._bm25 else []
        return rrf_fuse([vec_order, kw_order], k=self.rrf_k)

    def _hybrid_retrieve(self, question: str, k: int) -> list[dict]:
        """向量召回 + BM25 召回，用 RRF 只看名次融合。

        为什么不是「加权求和」：余弦分数在 0~1，BM25 分数可以到几十，
        两者量纲不同，权重只能靠试；RRF 只用排名，天然免疫量纲差异，
        也不需要为这一个数据集调参。
        """
        return [self._item_doc(self.items[i], score) for i, score in self._fuse(question)[:k]]

    def _rank_tables(self, question: str) -> list[str]:
        """把文档排名归并成表排名，返回表名（相关度降序）。

        为什么按表归并、而不是只在结构文档里选：口径文档（「销售额与 GMV 口径」）
        标注了 orders，是很强的表信号；而结构文档字段多、通用词多，反而容易让
        customers 这种「什么字段都有」的表排到第一。归并后一张表取它所有命中文档
        里最好的一次名次，顺带保证了「一张表只占一个候选位」。
        """
        best: dict[str, float] = {}
        for item_idx, score in self._fuse(question):
            for table in self.items[item_idx].get("tables") or []:
                if table not in best:
                    best[table] = score       # 融合分降序，第一次出现即最好名次
        return list(best)

    def _table_level_retrieve(self, question: str, k: int | None = None) -> list[dict]:
        """先选表，再把这些表的结构/取值/关系/口径全部展开。

        两池预算：表池放结构、取值、关系；口径池独立，避免「结构太长把业务口径挤掉」——
        口径被挤掉的后果是模型按字面算数，结果不报错但偏大。
        """
        want = max(1, int(k or self.table_k))
        ranked = self._rank_tables(question)
        if not ranked:
            return self._hybrid_retrieve(question, self.top_k)

        # 选表：一张表只占一个候选位，不会出现「同一张表占两个名额」
        chosen = ranked[:want]
        chosen_set = set(chosen)

        schema_docs: list[dict] = []
        for table in chosen:
            for item_idx in self._schema_idx:
                if table in self.items[item_idx]["tables"]:
                    schema_docs.append(self._item_doc(self.items[item_idx]))
                    break

        value_docs: list[dict] = []
        for table in chosen:
            for item in self.items:
                if item.get("kind") == "values" and table in (item.get("tables") or []):
                    value_docs.append(self._item_doc(item))
                    break

        # 关系只取「选中表之间」的那几条：整篇关系文档在千表规模下会有几百条，塞不下
        related: list[dict] = []
        if len(chosen) >= 2:
            subset = [r for r in self.relations
                      if r.parent in chosen_set and r.child in chosen_set]
            if subset:
                text = self.source.relation_document(subset)
                if text:
                    related.append(
                        {"kind": "relations", "tables": [], "text": text, "scope": "global"}
                    )

        table_notes: list[dict] = []
        global_notes: list[dict] = []
        for item in self.items:
            if item.get("kind") not in ("business", "metrics"):
                continue
            if item.get("scope") == "global":
                global_notes.append(self._item_doc(item))
            elif chosen_set & set(item.get("tables") or []):
                table_notes.append(self._item_doc(item))

        table_budget = int(self.context_chars * 0.75)
        note_budget = max(200, self.context_chars - table_budget)

        schema_pick: list[dict] = []
        used = 0
        for doc in schema_docs:
            # 至少保一张结构文档：预算再紧也不能让模型手里没有字段清单
            if schema_pick and used + len(doc["text"]) > table_budget:
                break
            schema_pick.append(doc)
            used += len(doc["text"])

        extra_pick: list[dict] = []
        for doc in value_docs + related:
            if used + len(doc["text"]) > table_budget:
                continue
            extra_pick.append(doc)
            used += len(doc["text"])

        note_pick: list[dict] = []
        note_used = 0
        for doc in table_notes + global_notes:
            if note_pick and note_used + len(doc["text"]) > note_budget:
                continue
            note_pick.append(doc)
            note_used += len(doc["text"])

        # 顺序即提示词顺序：先表结构 → 再业务规则 → 最后取值与关系
        return schema_pick + note_pick + extra_pick

    @staticmethod
    def _item_doc(item: dict, score: float | None = None) -> dict:
        """items 里的一条文档 → 上层统一结构（RRF 分数可选）。"""
        out = {
            "kind": item.get("kind", ""),
            "tables": list(item.get("tables") or []),
            "text": item.get("text", ""),
        }
        if score is not None:
            out["score"] = round(float(score), 6)
        return out

    def retrieve_with_score(self, question: str, k: int | None = None) -> list[dict]:
        """评测用：带余弦分数，可对比不同 embedding 的区分度。"""
        k = k or self.top_k
        if hasattr(self.vectorstore, "similarity_search_with_score"):
            pairs = self.vectorstore.similarity_search_with_score(question, k=k)
            return [
                {"tables": [t for t in d.metadata.get("tables", "").split(",") if t],
                 "text": d.page_content, "score": round(float(s), 4)}
                for d, s in pairs
            ]
        return [{**d, "score": None} for d in self.retrieve(question, k)]

    @staticmethod
    def context(docs: list[dict]) -> str:
        return "\n\n".join(f"[{i + 1}] {d['text']}" for i, d in enumerate(docs))

    @property
    def tables(self) -> list[str]:
        seen: list[str] = []
        for item in self.items:
            for t in item["tables"]:
                if t not in seen:
                    seen.append(t)
        return seen

    def relation_summary(self) -> dict:
        """按来源统计关系条数：一眼看出这个库的关系有多少是猜的。"""
        out = {"manual": 0, "ddl": 0, "foreign_key": 0, "log": 0, "inferred": 0}
        for rel in self.relations:
            out[rel.origin] = out.get(rel.origin, 0) + 1
        out["total"] = len(self.relations)
        out["confirmed"] = sum(1 for r in self.relations if r.confidence == "confirmed")
        out["with_log_support"] = sum(1 for r in self.relations if r.support)
        out["skipped"] = len(self.relation_notes)
        return out

    def __len__(self) -> int:
        return len(self.items)


def build_schema_store(
    settings,
    db_path: str | Path | None,
    notes_path: str | Path | None,
    namespace: str | None = None,
    source=None,
) -> SchemaStore:
    """工厂：按配置装配 embedding + 向量库，并绑定数据集 namespace。

    namespace 用数据集 id，切换数据集时旧向量保留在库里，切回来不必重算；
    rebuild 只清理当前 namespace，不影响其他数据集。

    source 传入时优先使用它（MySQL 直连靠这条路径），否则按 db_path 走 SQLite。
    """
    from .vectorstore import build_vectorstore

    src = source or SQLiteSource(db_path, notes_path)
    ns = namespace or Path(getattr(src, "db_path", db_path or "default")).stem
    embeddings, emb_meta = build_embeddings(settings)
    store, vs_meta = build_vectorstore(settings, embeddings, ns)
    return SchemaStore(
        db_path,
        notes_path,
        dim=settings.embedding_dim,
        top_k=settings.top_k,
        embeddings=embeddings,
        vectorstore=store,
        namespace=ns,
        backend={
            "embedding": emb_meta,
            "vectorstore": vs_meta,
            "namespace": ns,
            "retrieval": {
                "strategy": getattr(settings, "retrieval", "hybrid"),
                "rrf_k": getattr(settings, "rrf_k", 60),
                "level": getattr(settings, "retrieval_level", "table"),
                "table_k": getattr(settings, "table_k", 15),
                "context_chars": getattr(settings, "context_chars", 8000),
            },
        },
        source=src,
        retrieval=getattr(settings, "retrieval", "hybrid"),
        rrf_k=getattr(settings, "rrf_k", 60),
        level=getattr(settings, "retrieval_level", "table"),
        table_k=getattr(settings, "table_k", 15),
        context_chars=getattr(settings, "context_chars", 8000),
        hints_loader=_make_hints_loader(settings, ns),
    )


def _make_hints_loader(settings, dataset: str | None = None):
    """返回一个「给口径路径、读三份外部证据」的函数；测试或离线装配时可为 None。"""
    from .relations import load_hints

    audit_path = getattr(settings, "audit_path", None)
    mining = getattr(settings, "relation_log_mining", True)
    min_support = getattr(settings, "relation_log_min_support", 2)

    def loader(notes_path):
        if not notes_path and not audit_path:
            return None
        return load_hints(
            notes_path,
            audit_path=audit_path,
            min_support=min_support,
            mining=mining,
            dataset=dataset,
        )

    return loader
