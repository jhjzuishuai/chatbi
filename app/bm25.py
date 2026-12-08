# -*- coding: utf-8 -*-
"""BM25 关键词检索：零依赖，与向量检索用 RRF 融合。

为什么单独做一路，而不是只靠向量：

- 表名、字段名、枚举值都是**精确词**。用户问「stores 表在哪些城市」时，
  真正决定答案的是 `stores` 这个词，而不是语义相似度；
- 哈希向量（默认离线后端）只认字面，语义向量则可能把「品类」「商品」这类
  近义表达混在一起，导致目标表排到第 2、第 3；
- BM25 的 IDF 会压低「订单」这种每篇文档都出现的泛词，抬高 `stores`、
  `reviewer_id` 这种只出现在少数文档里的专有词，正好补上向量的短板。

两路召回用 RRF（Reciprocal Rank Fusion）融合：只看得票名次，不看原始分数，
所以不需要在「余弦 0~1」和「BM25 0~20」之间调权重 —— 这是工程上最省事、
也最不容易过拟合的做法。
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Iterable

from .embeddings import tokenize

# BM25 两个经典参数：k1 控制词频饱和速度，b 控制文档长度归一化强度。
# 1.5 / 0.75 是文献里的通用默认值，这里没有针对本数据集调参（避免过拟合 10 条用例）。
DEFAULT_K1 = 1.5
DEFAULT_B = 0.75


class BM25Index:
    """一个极简 BM25（Okapi）实现，只做「给定 query 返回文档下标与分数」。"""

    def __init__(
        self,
        documents: Iterable[str],
        k1: float = DEFAULT_K1,
        b: float = DEFAULT_B,
    ) -> None:
        self.k1 = float(k1)
        self.b = float(b)
        self.tokens: list[list[str]] = [tokenize(d) for d in documents]
        self.n = len(self.tokens)
        self.doc_len = [len(t) for t in self.tokens]
        self.avgdl = (sum(self.doc_len) / self.n) if self.n else 0.0
        self.tfs: list[Counter] = [Counter(t) for t in self.tokens]

        df: Counter = Counter()
        for tf in self.tfs:
            df.update(tf.keys())
        # 加 1 的平滑写法，保证没出现过的词 idf 也是正数、不出现除零
        self.idf = {
            word: math.log(1 + (self.n - freq + 0.5) / (freq + 0.5))
            for word, freq in df.items()
        }

    def __len__(self) -> int:
        return self.n

    def search(self, query: str, k: int | None = None) -> list[tuple[int, float]]:
        """返回 [(文档下标, 分数)]，按分数降序；未命中的文档不返回。"""
        if not self.n:
            return []
        # query 里的中文会同时产出单字和二元组，去重避免同一个词重复加分
        terms = list(dict.fromkeys(tokenize(str(query or ""))))
        if not terms:
            return []

        scored: list[tuple[int, float]] = []
        for i, tf in enumerate(self.tfs):
            dl = self.doc_len[i] or 1
            denom_norm = self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1.0))
            score = 0.0
            for term in terms:
                freq = tf.get(term)
                if not freq:
                    continue
                score += self.idf.get(term, 0.0) * (freq * (self.k1 + 1)) / (freq + denom_norm)
            if score > 0:
                scored.append((i, score))
        scored.sort(key=lambda pair: pair[1], reverse=True)
        return scored[:k] if k else scored


def rrf_fuse(
    rankings: list[list[int]],
    k: int = 60,
) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion：score(d) = Σ 1 / (k + rank_i(d))。

    k 默认 60 出自原论文（Cormack et al., 2009）：它把「第 1 名」和「第 2 名」
    的差距压得比较平，避免某一路的极端高分独占结果。rank 从 1 开始计。
    """
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
