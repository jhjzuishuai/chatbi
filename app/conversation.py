# -*- coding: utf-8 -*-
"""多轮会话：追问改写 + 上下文记忆，让界面里的连续提问不丢主题。

Text2SQL 里最典型的失败是「上一问 GMV，下一问『那按月呢』」——
短追问本身不含任何表/指标关键词，Schema RAG 会召回错误的上下文，
离线生成器也会掉进 fallback。本模块在进图之前把追问补全成独立问题。
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field

# 追问信号：中文口语里表示「沿用上一问」的词。
# 注意不能用 \b：中文字符同属 \w，「改成按品类」里的「改成|按」之间没有词边界，
# 早期版本因此漏识别了无尾缀、无标点的追问。改用「后面不是 ASCII 词字符」判断，
# 既覆盖中文/标点/结尾，又不会把英文单词前缀误判成追问。
_FOLLOWUP = re.compile(
    r"^\s*(那|再|又|还|然后|接着|换成|改成|按|那按|如果|要是|同上|这个|它|上面|刚才)(?![A-Za-z0-9_])|"
    r"^\s*(那|再).{0,6}(呢|吗|吧)?\s*$|呢\s*$|怎么样\s*$|多少呢\s*$",
    re.IGNORECASE,
)
# 维度替换意图：用户想把上一问的分组维度换掉
_DIMENSION = {
    "按月": "按月统计", "每月": "按月统计", "各月": "按月统计", "月度": "按月统计",
    "按品类": "每个品类的销售额", "品类": "每个品类的销售额", "分类": "每个品类的销售额",
    "按城市": "各城市有多少客户", "城市": "各城市有多少客户",
    "按商品": "销量最高的商品", "商品": "销量最高的商品",
    "按客户": "客户", "客户": "客户",
    "按门店": "门店", "门店": "门店",
}
_STRIP = re.compile(r"^\s*(那|再|又|然后|接着|同上|这个|它|上面|刚才|呢|吧|吗|，|,|、)+")


@dataclass
class Turn:
    question: str
    rewritten: str
    sql: str = ""
    tables: list[str] = field(default_factory=list)
    answer: str = ""
    status: str = "ok"
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {
            "question": self.question,
            "rewritten": self.rewritten,
            "sql": self.sql,
            "tables": list(self.tables),
            "answer": self.answer,
            "status": self.status,
            "created_at": self.created_at,
        }


class ConversationStore:
    """内存态会话（重启即清空，生产可换 Redis / DB checkpointer）。"""

    def __init__(self, max_turns: int = 20) -> None:
        self.max_turns = max_turns
        self._sessions: dict[str, list[Turn]] = {}
        self._lock = threading.Lock()

    def append(self, thread_id: str, turn: Turn) -> None:
        with self._lock:
            turns = self._sessions.setdefault(thread_id, [])
            turns.append(turn)
            if len(turns) > self.max_turns:
                del turns[: len(turns) - self.max_turns]

    def turns(self, thread_id: str) -> list[Turn]:
        with self._lock:
            return list(self._sessions.get(thread_id, []))

    def threads(self) -> list[dict]:
        with self._lock:
            return [
                {"thread_id": tid, "turns": len(ts), "updated_at": ts[-1].created_at}
                for tid, ts in self._sessions.items()
                if ts
            ]

    def clear(self, thread_id: str | None = None) -> None:
        with self._lock:
            if thread_id:
                self._sessions.pop(thread_id, None)
            else:
                self._sessions.clear()

    def last(self, thread_id: str) -> Turn | None:
        turns = self.turns(thread_id)
        return turns[-1] if turns else None

    def context(self, thread_id: str, n: int = 3) -> str:
        """给 live 模型注入的近期对话摘要（离线模式不使用，但接口一致）。"""
        recent = self.turns(thread_id)[-n:]
        if not recent:
            return ""
        return "\n".join(
            f"[{i + 1}] 问：{t.question} -> SQL：{t.sql or '（无）'}"
            for i, t in enumerate(recent)
        )


def rewrite(question: str, history: list[Turn]) -> tuple[str, bool]:
    """把追问补全成可独立检索的问题，返回 (改写后问题, 是否发生改写)。

    规则刻意保持可读：只做「沿用上一问主题 + 替换/追加维度」两件事，
    不引入第二个模型，避免为了小功能增加一次不可控的 LLM 调用。
    """
    q = (question or "").strip()
    if not q or not history:
        return q, False
    if not _FOLLOWUP.search(q):
        return q, False

    previous = history[-1].rewritten or history[-1].question
    # 去掉口语追问词，留下真正的意图片段
    intent = _STRIP.sub("", q).strip()
    if not intent:
        return previous, True

    # 用户想换维度：把上一问主体保留，换成新维度表达
    for key, phrase in _DIMENSION.items():
        if key in intent:
            return f"{previous}；{phrase}", True

    # 其余追问：把意图追加到上一问，保证关键词仍在
    return f"{previous}；{intent}", True


def is_followup(question: str) -> bool:
    return bool(_FOLLOWUP.search((question or "").strip()))
