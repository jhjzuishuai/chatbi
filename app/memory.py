# -*- coding: utf-8 -*-
"""长期记忆：把「越聊越长的历史」压成摘要，把「反复要说的偏好」外置成事实。

两层分开，是因为它们解决的是两个不同的问题：

1. 摘要（summary）——上下文长度问题。最近几轮原样保留，更早的压成一行一条。
   只做「问 / 表 / 状态」三要素，不做花哨总结：这一层不需要语义，只需要可追溯。
2. 偏好（preferences）——重复表达问题。「金额用万元」说过一次，就不该问第二遍。
   存的是键值对而不是自由文本，因为键值对能被程序判断冲突，自由文本不能。

两个设计取舍（都是踩过坑之后的结论）：

- **不用第二个模型做摘要**：规则可复现、离线可跑、能写测试；接了大模型只换
  `compact` 的实现，接口不变。
- **只从显式表达里提偏好**：必须有「以后 / 默认 / 一律 / 每次」这类线索词才记。
  早期版本直接从「按品类统计销售额」里抽「默认维度=品类」，结果一次性的分组
  需求被当成长期约束，下一轮问「按城市」时两个偏好打架 —— 宁可少记，不要记错。
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterable

# 线索词：没有这些词就不认为是长期约定
_CUES = ("以后", "默认", "一律", "统一", "每次", "下次", "都按", "都用", "记住")

_PREF_RULES: tuple[tuple[str, re.Pattern[str], Any], ...] = (
    ("金额单位", re.compile(r"(?:用|按|以|单位(?:是|为))\s*(万元|千元|元)"),
     lambda m: m.group(1)),
    ("默认维度", re.compile(r"(?:按|以)\s*(月份?|品类|分类|城市|商品|客户|门店)"),
     lambda m: "月" if m.group(1).startswith("月") else m.group(1)),
    ("数据口径", re.compile(r"(?:只看|仅看|只要)\s*(已完成|已支付|未取消)"),
     lambda m: f"仅{m.group(1)}"),
    ("数据口径", re.compile(r"(?:包含|含)\s*退款"), lambda m: "含退款"),
    ("时间范围", re.compile(r"最近\s*(\d+)\s*(个月|天|周)"),
     lambda m: f"最近{m.group(1)}{m.group(2)}"),
)

_MAX_SUMMARY_LINES = 12


def extract_preferences(question: str) -> list[dict]:
    """从一句话里抽稳定偏好；没有线索词就返回空 —— 一次性需求不进长期记忆。"""
    q = str(question or "").strip()
    if not q or not any(cue in q for cue in _CUES):
        return []
    found: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for key, pattern, fmt in _PREF_RULES:
        for match in pattern.finditer(q):
            value = fmt(match)
            if (key, value) in seen:
                continue
            seen.add((key, value))
            found.append({"key": key, "value": value})
    return found


def _turn_field(turn: Any, name: str, default: Any = "") -> Any:
    """兼容 Turn 对象与 dict：记忆层不依赖 conversation 模块的具体类型。"""
    if isinstance(turn, dict):
        return turn.get(name, default)
    return getattr(turn, name, default)


def summarize_turns(turns: Iterable[Any]) -> str:
    """把若干轮压成「问 / 表 / 状态」，超出上限丢最早的。"""
    lines: list[str] = []
    for turn in turns:
        question = str(_turn_field(turn, "question", "")).strip()
        tables = _turn_field(turn, "tables", []) or []
        status = _turn_field(turn, "status", "") or "ok"
        if not question:
            continue
        table_text = "、".join(tables) if tables else "（未命中表）"
        lines.append(f"{question}｜{table_text}｜{status}")
    if len(lines) > _MAX_SUMMARY_LINES:
        lines = lines[-_MAX_SUMMARY_LINES:]
    return "\n".join(f"- {line}" for line in lines)


class LongTermMemory:
    """按 thread_id 存摘要与偏好，单个 JSON 文件，跨进程可读。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = self._load()

    # ------------------------------------------------------------ 存储
    def _load(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return {"threads": {}}
        if not isinstance(data, dict) or not isinstance(data.get("threads"), dict):
            return {"threads": {}}
        return data

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(self.path)      # 原子替换，避免半截文件
        except OSError:
            pass                        # 记忆写不进去不该让问答失败

    def _thread(self, thread_id: str, create: bool = False) -> dict[str, Any]:
        threads = self._data.setdefault("threads", {})
        if create:
            return threads.setdefault(
                thread_id, {"summary": "", "preferences": {}, "updated_at": 0.0}
            )
        return threads.get(thread_id, {"summary": "", "preferences": {}, "updated_at": 0.0})

    # ------------------------------------------------------------ 偏好
    def observe(self, thread_id: str, question: str) -> list[dict]:
        """记录一句话里出现的显式偏好，返回本次新增/更新的条目。"""
        found = extract_preferences(question)
        if not found or not thread_id:
            return []
        with self._lock:
            node = self._thread(thread_id, create=True)
            prefs = node.setdefault("preferences", {})
            for item in found:
                slot = prefs.setdefault(item["key"], {"value": item["value"], "hits": 0})
                slot["value"] = item["value"]
                slot["hits"] = int(slot.get("hits", 0)) + 1
                slot["updated_at"] = time.time()
            node["updated_at"] = time.time()
            self._save()
        return found

    def set_preference(self, thread_id: str, key: str, value: str) -> dict:
        """显式写入（前端设置项 / 集成方调用），不需要线索词。"""
        key = str(key or "").strip()
        value = str(value or "").strip()
        if not thread_id or not key or not value:
            raise ValueError("thread_id / key / value 都不能为空")
        with self._lock:
            node = self._thread(thread_id, create=True)
            prefs = node.setdefault("preferences", {})
            slot = prefs.setdefault(key, {"hits": 0})
            slot["value"] = value
            slot["hits"] = int(slot.get("hits", 0)) + 1
            slot["updated_at"] = time.time()
            node["updated_at"] = time.time()
            self._save()
        return {"key": key, "value": value}

    def preferences(self, thread_id: str) -> list[dict]:
        node = self._thread(thread_id)
        prefs = node.get("preferences") or {}
        return [
            {"key": k, "value": v.get("value", ""), "hits": int(v.get("hits", 0))}
            for k, v in sorted(prefs.items())
        ]

    # ------------------------------------------------------------ 摘要
    def summary(self, thread_id: str) -> str:
        return str(self._thread(thread_id).get("summary") or "")

    def compact(self, thread_id: str, turns: list[Any], keep: int = 4) -> dict:
        """把最近 keep 轮之前的对话压进摘要；不足 keep 轮时不动。

        摘要按时间顺序累积，超过上限时丢**最早**的——它只承担「近期背景」，
        份量重的长期约定应该走偏好（键值对、不设上限），而不是指望摘要别被截掉。
        """
        keep = max(1, int(keep))
        if len(turns) <= keep:
            return {"compacted": False, "kept": len(turns), "summary": self.summary(thread_id)}
        head = turns[:-keep]
        fresh = summarize_turns(head)
        if not fresh:
            return {"compacted": False, "kept": keep, "summary": self.summary(thread_id)}
        with self._lock:
            node = self._thread(thread_id, create=True)
            previous = str(node.get("summary") or "").strip()
            merged = f"{previous}\n{fresh}".strip() if previous else fresh
            lines = [ln for ln in merged.splitlines() if ln.strip()]
            if len(lines) > _MAX_SUMMARY_LINES:
                lines = lines[-_MAX_SUMMARY_LINES:]
            node["summary"] = "\n".join(lines)
            node["updated_at"] = time.time()
            self._save()
        return {
            "compacted": True,
            "dropped": len(head),
            "kept": keep,
            "summary": node["summary"],
        }

    # ------------------------------------------------------------ 注入
    def render(self, thread_id: str) -> str:
        """渲染成可直接塞进系统提示词的一段话；没有记忆时返回空串。"""
        if not thread_id:
            return ""
        prefs = self.preferences(thread_id)
        summary = self.summary(thread_id)
        if not prefs and not summary:
            return ""
        blocks: list[str] = []
        if prefs:
            lines = "\n".join(f"- {p['key']}：{p['value']}" for p in prefs)
            blocks.append(
                "已知用户偏好（跨轮沿用；与本轮问题冲突时，以本轮问题为准）：\n" + lines
            )
        if summary:
            blocks.append(
                "更早的对话已压缩为摘要，仅作背景参考，不要当成当前问题：\n" + summary
            )
        return "\n\n".join(blocks)

    def snapshot(self, thread_id: str) -> dict:
        return {
            "thread_id": thread_id,
            "summary": self.summary(thread_id),
            "preferences": self.preferences(thread_id),
            "prompt_block": self.render(thread_id),
        }

    def clear(self, thread_id: str | None = None) -> dict:
        with self._lock:
            threads = self._data.setdefault("threads", {})
            if thread_id:
                threads.pop(thread_id, None)
            else:
                threads.clear()
            self._save()
        return {"cleared": True, "thread_id": thread_id}
