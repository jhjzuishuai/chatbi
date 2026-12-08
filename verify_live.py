# -*- coding: utf-8 -*-
"""填完自己的 API Key 后，一键自检「DeepSeek chat + 阿里云百炼 embedding」链路。

    D:/rag> .venv/Scripts/python.exe verify_live.py

不打印密钥明文，不改动业务数据；临时向量库只写在项目内 .tmp/ 下。
每一项都会真实发出 HTTP 请求，失败时给出对应的排查提示，不用猜哪里配错了。

注意：百炼 text-embedding-v3 单次最多收 10 条文本，本项目已按
BI_EMBEDDING_BATCH_SIZE 自动分批（见 app/embeddings.py）。
"""
from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

# 必须在 import app.config 之前加载：Settings 在模块导入时就读环境变量。
# override=False 与服务保持一致（shell / PyCharm 显式设置的环境变量优先）。
load_dotenv(ROOT / ".env", override=False)

from app.config import settings  # noqa: E402
from app.graph import BIRuntime  # noqa: E402
from app.react_agent import ReactBIAgent  # noqa: E402
from app.schema_store import build_schema_store  # noqa: E402

PASS: list[bool] = []
_VERIFY_VEC = ROOT / ".tmp" / "verify_vectors.db"


def mask(value: str | None) -> str:
    """只显示首尾各 4 位，密钥明文绝不打印。"""
    if not value:
        return "未填写"
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}...{value[-4:]}"


def hint(exc: Exception) -> str:
    text = f"{type(exc).__name__}: {exc}".lower()
    if "配置不完整" in str(exc):
        return "按上面打叉的行编辑 .env（可从 .env.example 复制），填完两个 Key 后重跑。"
    if "401" in text or "unauthorized" in text or "authentication" in text or "invalid_api_key" in text:
        return ("密钥不对或串了厂商：OPENAI_API_KEY 只能是 DeepSeek 的 Key，"
                "BI_EMBEDDING_API_KEY 只能是阿里云百炼的 Key；确认 .env 已保存、没有多余空格。")
    if "batch size" in text or "invalidparameter" in text or "input.contents" in text:
        return ("百炼 text-embedding-v3 单次最多 10 条文本：本项目已按 "
                "BI_EMBEDDING_BATCH_SIZE 自动分批。若你把它改成了大于 10 的值，"
                "改回 10（或更小）；若仍报错，把 .env 里这一项整行删掉用默认值。")
    if "404" in text or "not found" in text:
        return ("端点路径不对：DeepSeek 用 https://api.deepseek.com；百炼必须是 "
                "https://dashscope.aliyuncs.com/compatible-mode/v1（末尾 /v1 不能少）。")
    if "429" in text or "quota" in text or "rate" in text or "balance" in text:
        return "额度 / 限流：检查对应平台余额与 QPS 限制，稍后重试。"
    if "timeout" in text or "connect" in text or "timed out" in text:
        return "网络不通：检查代理 / 防火墙，或先用浏览器确认该端点可访问。"
    if "winerror 32" in text or "being used by another process" in text:
        return "临时向量库被占用：关掉正在运行的服务后重跑，或直接删掉 .tmp/verify_vectors.db。"
    return "看上面的原始异常；也可先在对应平台控制台确认模型已开通、endpoint 名称没写错。"


def step(title: str, fn):
    print(f"\n[{len(PASS) + 1}] {title}")
    t0 = time.perf_counter()
    try:
        info = fn()
    except Exception as exc:
        PASS.append(False)
        print(f"  x 失败：{type(exc).__name__}: {exc}")
        print(f"    排查：{hint(exc)}")
        return None
    PASS.append(True)
    elapsed = round((time.perf_counter() - t0) * 1000)
    print(f"  v 通过：{info}  ({elapsed} ms)")
    return info


def check_config():
    batch = getattr(settings, "embedding_batch_size", 10)
    rows = [
        ("BI_MODE", settings.mode, "live", settings.mode == "live"),
        ("OPENAI_API_KEY / DeepSeek", mask(settings.api_key), "已填", bool(settings.api_key)),
        ("OPENAI_BASE_URL / DeepSeek", settings.base_url or "未填写", "已填", bool(settings.base_url)),
        ("OPENAI_MODEL", settings.model, "deepseek-chat", True),
        ("BI_EMBEDDING_BACKEND", settings.embedding_backend, "openai",
         settings.embedding_backend == "openai"),
        ("BI_EMBEDDING_API_KEY / 百炼", mask(settings.embedding_api_key), "已填",
         bool(settings.embedding_api_key)),
        ("BI_EMBEDDING_BASE_URL / 百炼", settings.embedding_base_url or "未填写", "已填",
         bool(settings.embedding_base_url)),
        ("BI_EMBEDDING_MODEL", settings.embedding_model, "text-embedding-v3", True),
        ("BI_EMBEDDING_BATCH_SIZE", batch, "≤10（百炼上限）", 1 <= batch <= 10),
        ("BI_AGENT_MODE", settings.agent_mode, "workflow 或 react",
         settings.agent_mode in ("workflow", "react")),
    ]
    for label, value, expect, ok in rows:
        print(f"    {'v' if ok else 'x'} {label:<34} {value}   (期望 {expect})")
    missing = [label for label, _, _, ok in rows if not ok]
    if missing:
        raise RuntimeError("配置不完整：" + "、".join(missing))
    return (f"chat={settings.model} @ {settings.base_url}；"
            f"embedding={settings.embedding_model} @ {settings.embedding_base_url}")


def check_chat():
    from langchain_openai import ChatOpenAI

    kwargs: dict = {
        "model": settings.model, "temperature": 0,
        "timeout": 30, "max_retries": 0,
    }
    if settings.base_url:
        kwargs["base_url"] = settings.base_url
    if settings.api_key:
        kwargs["api_key"] = settings.api_key
    out = ChatOpenAI(**kwargs).invoke("只回复两个字母 OK，不要别的")
    return f"{settings.model} 返回 {str(out.content)[:48]!r}"


def check_embedding():
    from langchain_openai import OpenAIEmbeddings

    kwargs: dict = {
        "model": settings.embedding_model,
        "check_embedding_ctx_length": False,
        "timeout": 30, "max_retries": 0,
    }
    if settings.embedding_base_url:
        kwargs["base_url"] = settings.embedding_base_url
    if settings.embedding_api_key:
        kwargs["api_key"] = settings.embedding_api_key
    vec = OpenAIEmbeddings(**kwargs).embed_query("零售 GMV 与已完成订单口径")
    return f"{settings.embedding_model} 返回 {len(vec)} 维语义向量"


def _reset_verify_db():
    """只在自检开始前清一次临时向量库；运行中绝不删（Windows 文件占用会报错）。

    若删不掉（上次连接仍占用），就清空 verify-live namespace：否则上次遗留的
    低维假向量会和本次真实向量混在一起，余弦检索会读到长度不匹配的行。
    """
    try:
        if _VERIFY_VEC.exists():
            _VERIFY_VEC.unlink()
        return
    except OSError:
        pass
    try:
        import sqlite3
        con = sqlite3.connect(_VERIFY_VEC)
        con.execute("DELETE FROM vectors WHERE namespace=?", ("verify-live",))
        con.commit()
        con.close()
    except Exception:
        pass


def _verify_settings():
    """自检用配置：向量库落到项目内 .tmp/，不碰正式的 data/vectors.db。

    第 3、4 步共用同一个路径，避免反复删除被 SQLite 连接占用的文件。
    """
    return replace(settings, vector_backend="sqlite", vector_path=_VERIFY_VEC)


def check_rag():
    cfg = _verify_settings()
    store = build_schema_store(cfg, cfg.db_path, cfg.schema_notes, "verify-live")
    top = store.retrieve("GMV 怎么算", 2)
    emb = store.backend["embedding"]
    return (f"embedding={emb['backend']}（批量上限 {emb.get('batch_size') or '不限'} 条/请求），"
            f"vectorstore={store.backend['vectorstore']['backend']}，"
            f"索引 {len(store)} 条，top1 表={top[0]['tables'] if top else '—'}")


def check_end_to_end():
    cfg = _verify_settings()
    runtime = BIRuntime(cfg)
    query = runtime.query("已完成订单的总销售额是多少？")
    agent = ReactBIAgent(cfg, runtime)
    react = agent.chat("有哪些表？", "verify-thread")
    return (f"问答 generator={query['generator']}，status={query['status']}，"
            f"sql={query['sql'][:58]!r}；ReAct status={react['status']}，"
            f"tools={react['tools_used']}，轨迹 {len(react['trajectory'])} 步")


def main() -> int:
    print("=" * 72)
    print("live 链路自检：DeepSeek（SQL 生成 / 自纠错 / ReAct 决策）")
    print("            + 阿里云百炼 text-embedding-v3（Schema RAG 语义向量）")
    print("=" * 72)
    if not (ROOT / ".env").exists():
        print("提示：未找到 .env，当前读的是系统环境变量；建议先 copy .env.example .env")

    config_ok = step("配置检查（密钥只显示首尾 4 位）", check_config)
    if config_ok is None:
        # 配置不完整时不要继续：降级路径也能跑通，会给出「部分通过」的假象
        print("\n配置不完整，已跳过后续真实调用检查；改好 .env 后重跑即可。")
        return 1
    _reset_verify_db()
    step("1) DeepSeek chat 端点连通", check_chat)
    step("2) 百炼 embeddings 端点连通", check_embedding)
    step("3) 语义向量写入持久化 RAG 索引", check_rag)
    step("4) 端到端：真实问答 + ReAct 工具调用", check_end_to_end)

    ok = sum(PASS)
    print("\n" + "=" * 72)
    print(f"结果：{ok}/{len(PASS)} 项通过")
    if ok == len(PASS):
        print("全部通过 -> 启动服务：.venv/Scripts/python.exe run.py")
        print("打开「设置与接口」页应看到：大模型是否启用 = 是（live，真实调用）、")
        print("Embedding 后端 = openai（语义向量，真实调用）、ReAct 可用 = 可用。")
    else:
        print("有失败项：按上面的排查提示处理；配置类问题改 .env 后重跑即可。")
    return 0 if ok == len(PASS) else 1


if __name__ == "__main__":
    sys.exit(main())
