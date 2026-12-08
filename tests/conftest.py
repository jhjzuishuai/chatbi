# -*- coding: utf-8 -*-
"""测试环境隔离：无论用户本地 .env 配了什么，回归测试始终跑离线。

app/config.py 会统一加载项目根的 .env；这里在 pytest 收集测试之前把关键变量
固定为 offline，避免用户填了真实 Key 后 pytest 跑去联网调用 DeepSeek / 百炼，
也保证全部测试在任何机器上结果一致。

同时把注册表、向量库、历史库、审计库都指向 .pytest_tmp/sandbox：
测试绝不能改写用户实际在用的数据集状态。
"""
from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

# config.py 用的是 load_dotenv(override=False)，已存在的环境变量不会被 .env 覆盖，
# 所以在这里显式赋值即可生效。
os.environ["BI_MODE"] = "offline"
os.environ["BI_EMBEDDING_BACKEND"] = "hash"
os.environ["BI_AGENT_MODE"] = "workflow"
# 检索粒度显式固定为 table（与生产默认一致）；需要测旧路径的用例自己传 level="doc"
os.environ["BI_RETRIEVAL_LEVEL"] = "table"
for _key in ("OPENAI_API_KEY", "BI_EMBEDDING_API_KEY"):
    os.environ.pop(_key, None)

# 运行时状态必须和真实使用隔离。
# 踩过的坑：只隔离了模型模式，没隔离数据集注册表，于是任何 import app.api 的测试
# 都会实例化全局 service 并改写真实的 data/datasets/manifest.json —— 跑一次测试，
# 用户刚在网页上切好的 MySQL 数据集就被重置回内置库了。
# 注意：config.py 的 dataclass 默认值在导入时求值，所以这几行必须早于 app.* 的导入。
#
# 临时根目录也留在项目内：用 PYTEST_DEBUG_TEMPROOT 而不是 --basetemp，
# 这样 pytest 只清理自己的 pytest-<n> 子目录，不会 rmtree 整个 .pytest_tmp。
_TMPROOT = Path(__file__).resolve().parents[1] / ".pytest_tmp"
_TMPROOT.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(_TMPROOT))

_SANDBOX = _TMPROOT / "sandbox"
try:
    if _SANDBOX.exists():
        shutil.rmtree(_SANDBOX, ignore_errors=True)
except OSError:
    # Windows 上目录被占用（杀软、残留句柄、沙箱把删除改成入回收站）时 rmtree
    # 仍可能抛错。与其让整个会话在 setup 阶段 ERROR，不如换一个唯一目录继续跑。
    _SANDBOX = _SANDBOX.with_name(f"sandbox-{uuid.uuid4().hex[:8]}")
_SANDBOX.mkdir(parents=True, exist_ok=True)
os.environ["BI_DATASETS_DIR"] = str(_SANDBOX / "datasets")
os.environ["BI_VECTOR_PATH"] = str(_SANDBOX / "vectors.db")
os.environ["BI_HISTORY_PATH"] = str(_SANDBOX / "history.db")
os.environ["BI_AUDIT_PATH"] = str(_SANDBOX / "audit.db")
# 长期记忆与确认提案也会落盘：不隔离就会把测试里的「偏好」写进用户真实记忆，
# 下次在网页上提问时莫名多出几条「金额单位=万元」。
os.environ["BI_MEMORY_PATH"] = str(_SANDBOX / "memory.json")
os.environ["BI_APPROVAL_PATH"] = str(_SANDBOX / "approvals.json")
# 业务规则文档同样按数据集落盘：不隔离的话，测试里上传的规则会留在用户真实的
# data/knowledge/<数据集id>.md，下次问答就拿着测试文案当业务口径。
os.environ["BI_KNOWLEDGE_DIR"] = str(_SANDBOX / "knowledge")
# 外部参考（汇率/节假日）也一样：接口测试会往里写，不隔离就把仓库里的
# data/reference.json 改成了测试文案，下次演示汇率莫名其妙变成用例值。
os.environ["BI_REFERENCE_PATH"] = str(_SANDBOX / "reference.json")
