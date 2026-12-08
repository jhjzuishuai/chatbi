# Retail Insight BI

用中文问「上月各品类卖了多少」，系统自己检索表结构与业务口径、生成 SQL、检查口径风险、  
只读执行，给出带表来源的答案与图表。可直连 38 表 / 12000 单的 MySQL 零售库，也能导入  
CSV 换任意数据集，不搬数据、不写死表名——一个面向大模型应用 / Agent 岗位的完整小型系统。

## 30 秒看懂：Text2SQL 的难点不在语法

模型把 `SELECT` 写错会立刻报错，一眼看得见。真正难的是**数字算错了、SQL 跑得通、还没人发现**。  
这个项目的重心就放在这上面：

| 问题 | 真实现象（38 表零售库实测） | 怎么处理 |
| --- | --- | --- |
| 一对多放大 | 订单连明细后 `SUM` 重复累加：1489 万算成 3587 万（**+140.9%**） | 读表基数，聚合字段来自「一」方又连了「多」方就提示，并给出改法 |
| 空外键丢行 | `customer_id` **27.8%** 为空，`INNER JOIN` 静默吃掉 **3337 单 / 410 万** | 探测空值 + 判断连接类型，报出具体行数与占比 |
| 名称匹配不上 | 用户说「澄野衬衫」，库里是「澄野 商务衬衫 2026款」，`LIKE` 匹配不到 | 区分名称类 / 编码类字段；匹配不到就回查并如实说「没有这个名称」，不拿 0 交卷 |

**实测**：376 项测试（375 通过 / 1 项缺 chroma 跳过）· 43 个接口 · 10/10 前端视图冒烟 ·  
检索按表归并取前 15 · 单次问答 4066 token / 1.2 次模型调用 · 风险探测 3.3 ms（命中缓存 0 ms）。

**四条主线**（对应岗位 JD 的高频关键词）：

- **RAG**：Schema RAG + 可切换 embedding（哈希 / 百炼 / Ollama 语义向量）+ 自研持久化向量库  
  （实现 LangChain `VectorStore` 接口）+ Recall@k / MRR 量化评测
- **Agent**：LangGraph 七节点工作流带**自纠错回环**（五步主线 + 重写 / 拒绝两个分支，模型看错误原因重写 SQL），以及  
  `bind_tools` + `ToolNode` 的 **ReAct 工具调用 Agent**（模型自主选工具、多步推理）
- **Agent 工程能力**：轨迹评测（工具选择准确率 / 轮次 / 无效调用率）、  
  人工确认（变更类动作 `interrupt` 暂停等批准）、长期记忆（偏好 + 摘要压缩）、  
  异质工具（数据 / 文档 / 外部参考 / 变更四类）
- **完整系统**：直连 MySQL（不搬数据、实时查、自动探测表关系）或导入 CSV/JSON（独立可写库 → 热重建索引）、  
  FastAPI 43 个接口、10 个前端视图、多轮会话、SSE 节点级流式、查询缓存、安全审计、  
  聚合口径风险检测、CSV 导出、离线评测

默认 `offline` 模式：不联网、不需要任何 API Key、不需要外部向量数据库服务，`pytest` 与  
`demo.py` 都能完整跑通。**但 offline 是规则降级，不算真 Agent**——它没有调用任何大模型。  
要真正用上大模型，按 **1.2 节**填两个 Key 切 `live`：DeepSeek 负责生成/重写 SQL 与 ReAct  
决策，阿里云百炼 `text-embedding-v3` 负责 Schema RAG 的语义向量。

> 定位：学习 / 演示型的完整系统，用来展示 RAG + Agent + Text2SQL 的工程链路，不是生产 BI 平台。  
> **约 14600 行代码**（Python 7272 + 前端 3621 + 测试 3730），全部可离线复现。

---

## 1. 快速开始

**环境完全自包含在 `D:\rag` 内**：虚拟环境是项目自带 `.venv`，所有运行时产物（SQLite 库、  
向量库、pytest 临时目录、pip 缓存、导入的数据集）都落在项目目录里，不写系统临时目录。

```bash
cd D:/rag

# 若 .venv 已存在（项目自带）可跳过；否则就地创建，依赖也装在项目内
python -m venv .venv
.venv/Scripts/python.exe -m pip install --cache-dir .cache/pip -r requirements.txt

# 端到端演示（离线，覆盖 RAG / 自纠 / 拦截 / 导入 / 评测 / Agent 状态）
.venv/Scripts/python.exe demo.py

# 回归测试（376 项，含 7 项 live 全链路 + 7 项分批适配 + 10 项数据集隔离 + 24 项数据源与聚合风险 + 12 项值域索引 + 12 项混合检索 + 2 项 ReAct 结果回填 + 58 项 Agent 工程能力 + 6 项向量后端 + 10 项表级检索 + 6 项值域采样规模 + 6 项可观测性 + 11 项规则文档隔离 + 10 项外部参考读写，临时目录固定在 .pytest_tmp/）
.venv/Scripts/python.exe -m pytest

# 前端冒烟测试（零第三方依赖，只需 Node >= 20）
node --experimental-default-type=module tests/frontend_smoke.mjs

# 填完 .env 的两个 Key 后，一键自检真实大模型链路（见 1.2 节）
.venv/Scripts/python.exe verify_live.py

# 启动服务，浏览器打开 http://127.0.0.1:8123
.venv/Scripts/python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 8123

# 或者在 PyCharm 里直接右键运行项目根的 run.py（见 1.1 节）
```

接真实大模型（DeepSeek + 阿里云百炼）：把 `.env.example` 复制为 `.env`，只改 3 行——  
`BI_MODE=live`、填 DeepSeek 的 `OPENAI_API_KEY`、填百炼的 `BI_EMBEDDING_API_KEY`，  
再跑 `verify_live.py` 自检。完整逐行说明见 **1.2 节**。

打开 `http://127.0.0.1:8123` 是免构建的 **Web 控制台**（侧栏 10 个页面）：智能问答看  
LangGraph 节点进度与自纠轨迹；Agent 实验室跑自纠演示与 ReAct 轨迹；数据集管理上传  
CSV/JSON、切换分析库、维护业务规则文档；RAG 后端查看 embedding / 向量库配置与策略对比；  
另有系统概览、数据字典、查询历史、评测看板、安全审计、设置（外部参考数据可在页面直接改）。  
API 文档在 `/docs`。

---

### 1.1 在 PyCharm 里启动

**第 1 步：打开工程**

`File -> Open...` 选**文件夹** `D:\rag`（不要只打开单个 `.py` 文件）。项目里已有 `.idea/`，PyCharm 会直接识别为已有工程。

**第 2 步：把解释器指向项目自带的 `.venv`**

`File -> Settings -> Project: rag -> Python Interpreter` -> 右上角 `Add Interpreter` -> `Add Local Interpreter...` -> 左侧选 **Existing** -> `Interpreter` 填：

```
D:\rag\.venv\Scripts\python.exe
```

点 OK / Apply。在底部 `Python Console` 里验证：

```python
import fastapi, langgraph, uvicorn
print(fastapi.__version__)
```

不报 `ModuleNotFoundError` 就对了。**别用系统 Python**，也别让 PyCharm 把依赖装到全局解释器。

**第 3 步：右键 `run.py` -> `Run 'run'`（零配置，推荐）**

项目根的 `run.py` 就是启动入口，它自动完成三件事：

- 把 `TMP / TEMP / TMPDIR / PIP_CACHE_DIR` 指向 `D:\rag` 内 —— 不往 C 盘系统临时目录写东西
- 固定 `8123` 端口（8000 常被本机其他应用占用），端口冲突自动顺延
- 服务就绪后自动开浏览器，并在控制台打印解释器、工作目录、访问地址

Run 窗口出现 `Uvicorn running on http://127.0.0.1:8123` 即成功。停止服务点 Run 窗口的**红色方块**。

> **为什么不能直接右键 `app/api.py`？** 它只定义了 `app = FastAPI()`，没有 `if __name__ == "__main__":` 入口，右键运行会「启动即退出」。`run.py` 补的就是这段入口，并把环境变量一并锁好。

**不用 `run.py` 也行：手动建一个 Run Configuration**

`Run -> Edit Configurations... -> + -> Python`，按下表填：

| 字段                    | 值                                                                                                               |
| --------------------- | --------------------------------------------------------------------------------------------------------------- |
| Name                  | `BI Server`                                                                                                     |
| 运行目标                  | 把 `Script path` 下拉切到 **Module name**，填 `uvicorn`                                                                |
| Parameters            | `app.api:app --host 127.0.0.1 --port 8123`                                                                      |
| Working directory     | `D:\rag`                                                                                                        |
| Python interpreter    | 第 2 步配好的 `.venv`                                                                                                |
| Environment variables | `TMP=D:\rag\.tmp;TEMP=D:\rag\.tmp;TMPDIR=D:\rag\.tmp;PIP_CACHE_DIR=D:\rag\.cache\pip;PYTHONDONTWRITEBYTECODE=1` |

**最省事：PyCharm 内置终端**

底部 `Terminal`（`Alt+F12`）一般会自动激活 `(.venv)`；没有就手动执行 `.venv\Scripts\activate.bat`（CMD）或 `.venv\Scripts\Activate.ps1`（PowerShell），然后：

```bash
.venv/Scripts/python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 8123
```

**常见坑**

| 现象                                           | 原因 / 处理                                                                                                   |
| -------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| `ModuleNotFoundError: No module named 'app'` | Working directory 不是 `D:\rag`（`app/` 是项目根下的包）                                                             |
| `FileNotFoundError: data/...`、前端静态资源 404     | 同上，`config.py` / `web/` / `data/` 全是相对项目根的路径                                                              |
| 打开页面是别的应用、或一片空白                              | 端口不对；8000 上常有别的服务，确认用 `8123`                                                                              |
| `address already in use`                     | 设 `BI_PORT=8124`；`run.py` 本来也会自动顺延并打印最终地址                                                                 |
| 缺 `langgraph` / `fastapi`                    | 解释器选错了，回第 2 步；确需装依赖用 `.venv/Scripts/python.exe -m pip install --cache-dir .cache/pip -r requirements.txt` |

跑测试：右键 `tests/` -> `Run 'pytest in tests'`，或终端 `.venv/Scripts/python.exe -m pytest`（应输出 `354 passed, 1 skipped`）。跑离线演示：右键 `demo.py` -> `Run 'demo'`。

---


### 1.2 接真实大模型（DeepSeek + 阿里云百炼）

**先把话说清楚**：`offline` 下 `app/llm.py` 的 `OfflineSQLGenerator` 只是按关键词匹配  
预置 SQL 模板，`app/react_agent.py` 根本不会构造 ReAct 图。它能把「RAG → SQL → 安全闸门  
→ 执行」整条链路跑通、可回归测试，但**没有调用任何大模型，所以不能叫 Agent**。  
真 Agent 的最低标准：模型拿到上下文 → 自己决定输出或调哪个工具 → 读错误再改。  
本项目在 `live` 模式下有四个位置真的发出 HTTP 请求：

| 位置       | 打到哪                          | 请求里带什么                                           | 代码                                                      |
| -------- | ---------------------------- | ------------------------------------------------ | ------------------------------------------------------- |
| SQL 生成   | DeepSeek `/chat/completions` | Schema RAG 检索到的表结构 + 业务口径 + 问题                   | `llm.py: LiveSQLGenerator.generate`                     |
| 自纠错      | DeepSeek `/chat/completions` | 上一条坏 SQL + 校验失败原因 + schema                       | `llm.py: revise` → `graph.py: _revise`                  |
| ReAct 决策 | DeepSeek `/chat/completions` | 7 个工具的 JSON Schema（`bind_tools`）+ 工具结果           | `react_agent.py: _build`                                |
| 语义向量     | 百炼 `/v1/embeddings`          | 22 条（结构 + 字段取值 + 口径）按 ≤10 条分批（10+10+2），以及每次检索的问题 | `embeddings.py: OpenAICompatEmbeddings.embed_documents` |

**第 1 步：复制配置，只改 3 行**

```bash
cd D:/rag
copy .env.example .env          # Git Bash 里用 cp .env.example .env
```

```diff
- BI_MODE=offline
+ BI_MODE=live
- OPENAI_API_KEY=
+ OPENAI_API_KEY=sk-你的DeepSeekKey
- BI_EMBEDDING_API_KEY=
+ BI_EMBEDDING_API_KEY=sk-你的百炼Key
```

其余 `.env.example` 已按这个组合写好：`OPENAI_BASE_URL=https://api.deepseek.com`、  
`OPENAI_MODEL=deepseek-chat`、`BI_EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`、  
`BI_EMBEDDING_MODEL=text-embedding-v3`、`BI_EMBEDDING_BACKEND=openai`。

`.env` 由 `app/config.py` 统一加载（`load_dotenv`），所以 PyCharm 右键 `run.py`、  
命令行 `uvicorn`、`demo.py`、`verify_live.py` 读的是同一份配置；如果 PyCharm 的  
Run Configuration 里另外设了环境变量，那个优先级更高。`tests/conftest.py` 会把  
回归测试强制固定为离线，所以你填了真实 Key 也不会让 `pytest` 去联网。

两个 Key **来自不同平台、不能混用**：`OPENAI_API_KEY` 只发给 api.deepseek.com，  
`BI_EMBEDDING_API_KEY` 只发给 dashscope.aliyuncs.com；百炼的 `base_url` 末尾 `/v1`  
不能少。只填一半也不会让服务崩：缺百炼 Key 时 embedding 自动降级为本地哈希，并在  
`/rag` 的 `fallback_reason` 里写明；缺 DeepSeek Key 时 `generator` 名字会变成  
`offline-rule-based (live 缺 OPENAI_API_KEY)`——两种都不静默假装用上了模型。

**第 2 步：一键自检（不用猜哪里配错）**

```bash
.venv/Scripts/python.exe verify_live.py
```

依次检查 5 环：配置完整性（密钥只显示首尾 4 位）→ DeepSeek chat 连通 → 百炼  
embeddings 连通并返回向量维度 → 语义向量写入 `SQLiteVectorStore` 且能检索 →  
一次真实问答 + 一次 ReAct 工具调用。每环失败都打印针对性提示：401 是 Key 串了厂商、  
404 是百炼漏了 `/v1`、400 `batch size` 是把批大小调过了 10、429 是额度、超时是网络。临时向量库写在 `.tmp/verify_vectors.db`，  
**不动正式的 `data/vectors.db`**。

**百炼的一个真实限制（已适配）**：`text-embedding-v3` 单次请求最多收 **10 条**文本，  
超出直接 400：`InternalError.Algo.InvalidParameter: batch size is invalid, it should not
be larger than 10.: input.contents`。建索引要一次向量化 22 条文档，而  
LangChain `OpenAIEmbeddings.chunk_size` 默认 1000，直接透传必失败。  
`app/embeddings.py` 的 `OpenAICompatEmbeddings.embed_documents` 按  
`BI_EMBEDDING_BATCH_SIZE`（默认 10）切批，并把底层 `chunk_size` 同步压到该值做双保险；  
返回顺序与输入严格一一对应。换 Ollama / vLLM 等无此限制的端点可自行调大。  
`tests/test_live_stack.py` 的假端点会真的对 >10 条返回 400，用回归测试锁住这个行为，  
`verify_live.py` 的配置检查也会拒绝大于 10 的批大小。

**第 3 步：启动，并确认模型真的在跑**

```bash
.venv/Scripts/python.exe run.py          # 或 uvicorn app.api:app --port 8123
```

服务启动时会用百炼重建 Schema RAG 索引（这就是「启动即调用 embedding」的原因；  
之后只有导入数据集 / 改口径文档才再调）。确认方式：

| 看哪里                 | 应该看到                                                                           |
| ------------------- | ------------------------------------------------------------------------------ |
| 设置与接口页              | 大模型是否启用 = 是（live，真实调用）；Embedding 后端 = openai（语义向量，真实调用）                        |
| `GET /health`       | `"llm_in_use": true`、`"embedding_in_use": true`、`"generator": "deepseek-chat"` |
| `POST /query`       | `"generator": "deepseek-chat"`、`"mode": "live"`、`"steps"` 含 `generate_sql`     |
| `GET /agent/status` | `"available": true` 与 7 个工具名                                                   |
| `POST /agent/chat`  | `trajectory` 含 `decision → tool_result → answer`，`tools_used` 非空               |

想让「智能问答」页也由模型自主选工具，把 `BI_AGENT_MODE` 改成 `react`：`/query` 与  
`/agent/chat` 都会走 ReAct，返回里带 `trajectory`、`tools_used`、`source: "react-agent"`。  
SSE 流式接口固定走工作流，因为 ReAct 没有节点级进度事件。

**一次问答的请求流向**（`live` + `workflow`）：

```text
问题 → 百炼 embeddings(问题) → 余弦 + BM25 排名 → 按表归并选 15 张 → 展开到 8000 字
     → DeepSeek chat(schema + 口径 + 问题) → 生成 SQL
     → sql_guard 校验 ─┬─ 通过 → SQLite 只读执行 → 汇总答案
                       └─ 语法错 → DeepSeek chat(坏 SQL + 失败原因) → 重写 → 再校验
```

**成本与边界**：embedding 只在索引重建时按文档数计费（内置库 22 条），chat 每次问答  
至少 1 次、触发自纠 +1 次、ReAct 每轮 1 次；缓存命中不再调模型。真实 Key 只放 `.env`  
（已 gitignore），`verify_live.py` 不打印明文。不填 Key 时 376 项测试仍可全离线跑通（1 项 chroma 后端跳过）。

## 2. 技术栈

| 层次    | 技术                                                                            | 在项目里的作用                                                |
| ----- | ----------------------------------------------------------------------------- | ------------------------------------------------------ |
| 编排    | **LangGraph 1.x**（`StateGraph` / 条件边 / 循环边 / `MessagesState` / `MemorySaver`） | 工作流七节点（五步主线 + 重写 / 拒绝两个分支）；ReAct Agent 的 `ToolNode` 循环 |
| Agent | **LangChain `StructuredTool` + `bind_tools` + `ToolNode`**                    | 7 个异质工具（数据 / 文档 / 外部 / 变更四类），模型自主规划                    |
| RAG   | **LangChain Core**（`Embeddings` / `VectorStore` / `Document`）                 | Schema RAG；两种 embedding + 两种向量库可切换                     |
| 向量库   | 自研 `SQLiteVectorStore`（实现 `VectorStore`）                                      | 持久化、按数据集 namespace 隔离、增量重建；可切 `InMemoryVectorStore`    |
| 模型    | `ChatOpenAI`（OpenAI 兼容）+ 离线规则生成器                                              | live 接 DeepSeek / 百炼 / Ollama；offline 零 Key 可复现        |
| 服务    | FastAPI + Pydantic + `StreamingResponse`                                      | 43 个 JSON / SSE 接口，请求校验与节点级流式                          |
| 数据源   | 自研 `BaseSource` 抽象（`SQLiteSource` / `MySQLSource` + `pymysql`）                | 文件导入与直连 MySQL 同一套接口，上层问答链路不感知方言差异                      |
| 安全    | 只读连接 / 只读事务 + 表白名单 + DDL·DML 黑名单 + 关系级聚合风险检测                                  | 「不报错但答错」的重复求和能被判出来                                     |
| 存储    | `sqlite3` 标准库                                                                 | 分析库（只读）、历史库、审计库、导入数据集库、向量库                             |
| 前端    | 原生 ES Modules + 手写 CSS / SVG 图表                                               | 10 个视图，免构建、无 CDN、断网可跑                                  |
| 测试    | pytest 376 项（含本地假 OpenAI 端点的 live 链路）+ Node DOM 垫片                            | 后端全链路 + 前端 10 视图真实渲染                                   |

依赖只有 10 个：`langgraph`、`langchain-core`、`langchain-openai`、`fastapi`、`uvicorn`、  
`python-dotenv`、`numpy`、`pymysql`、`pytest`、`httpx`。上游需要 20 个（含 `torch`、CUDA 运行时、  
`chromadb`、`sentence-transformers`、`streamlit`、`sqlglot`），且要求 Python ≥ 3.13；  
本项目自带 `.venv` 为 **Python 3.12.10**（当前依赖组合 `langchain-core 1.8` / `numpy 2.5` /  
`fastapi 0.165` 实际要求 3.12+，建议直接用 3.12）；无模型下载、无 GPU、无外部服务。

---

## 3. 两条 Agent 编排路径

### 3.1 工作流 + 自纠错回环（`app/graph.py`，默认，offline 可跑）

```
START → retrieve_schema → generate_sql → validate ─┬─ valid ─────────→ execute → summarize → END
                                                   ├─ 可恢复错误 ─→ revise ─┐
                                                   │                        └→ validate（回环）
                                                   └─ 安全错误 ──→ reject → END
```

关键代码：

```python
def _route_after_validate(self, state):
    if state.get("valid"):
        return "execute"
    if recoverable(state.get("reas on", "")) and state.get("retry_count", 0) < self.max_retries:
        return "revise"
    return "reject"

builder.add_conditional_edges("validate", self._route_after_validate,
    {"execute": "execute", "revise": "revise", "reject": "reject"})
builder.add_edge("revise", "validate")      # 循环边：重写后重新校验
```

`revise` 节点把「错误 SQL + 失败原因 + schema 上下文」回灌模型重写，并按 `retry_count`  
设预算防死循环（`graph.invoke(..., config={"recursion_limit": 25})`）。  
**安全类错误（DDL / DML / 多语句 / 注释 / 越权表）一律直接 `reject`** —— 不给模型第二次  
机会去「重写」一条攻击语句，这是刻意设计。只有语法错误与空输出才进入回环。

`offline` 模式没有 LLM，自纠诚实降级为「保守查询」；`live` 模式才是由模型阅读错误信息后  
重新生成。真实演示：问「演示自纠」→ 生成器产出 `SELECT FROM orders WHERE` → `EXPLAIN`  
预检失败 → 回环重写 → 第二次校验通过 → `status=ok`、`retry_count=1`。


### 3.2 ReAct 工具调用 Agent（`app/react_agent.py` + `app/tools.py`，需 live）

`ChatOpenAI(...).bind_tools(tools)` + `ToolNode` + 条件边构成标准 ReAct 循环，  
`MemorySaver` 按 `thread_id` 保存跨请求状态。模型自主决定调用哪个工具、调几次：

| 工具                 | 类别 | 作用                                       |
| ------------------ | -- | ---------------------------------------- |
| `list_tables`      | 数据 | 列出当前数据集可查询的表                             |
| `describe_table`   | 数据 | 查看字段、类型与行数（越权表直接返回 error）                |
| `search_schema`    | 数据 | 走 Schema RAG 查指标口径与字段取值                  |
| `search_docs`      | 文档 | 查业务规则（退款是否计入、为什么对不上）；表结构里没有这类答案          |
| `lookup_reference` | 外部 | 查汇率 / 单位换算 / 节假日，查不到返回 `not_found` 而不是编造 |
| `run_readonly_sql` | 数据 | 执行只读 SELECT，**内部复用主链路同一套安全闸门**           |
| `save_as_dataset`  | 变更 | **只登记提案，不执行**；真正写入在人工确认之后                |

工具刻意做成**异质**的：只给同类的只读 SQL 工具，考不出「工具选择」能力，也考不出  
「选错了怎么纠」。描述里都写清「什么时候该用我、什么时候别用」——模型选错工具，  
八成不是它笨，而是描述只说了「我能干什么」。

`/agent/chat` 返回完整 `trajectory`（模型决策 → 工具结果 → 最终回答）。  
**护栏内建在工具实现里，不靠 prompt 让模型自觉**——这是 Agent 安全性最容易被追问的点。

`BI_AGENT_MODE=react` 时 `/query` 也会走这条路径（`service.py: _query_via_react` 把轨迹  
映射成问答响应），返回里带 `trajectory`、`tools_used`、`source: "react-agent"`；  
默认 `workflow` 仍是七节点图。这个开关以前只写在展示字段里、是个假的，现在真实生效，  
缓存键也带上了 `agent_mode`，两种路径的结果不会互相复用。SSE 流式固定走工作流。

`offline` 下 `/agent/status` 明确返回 `available: false`，`/agent/chat` 返回  
`status: unavailable` 与原因，**不伪造轨迹**。要启用需 `BI_MODE=live` 配真模型。

### 3.3 人工确认：写操作必须停下来等人（`app/hitl.py`）

执行层是物理只读的（SQLite `mode=ro`、MySQL 靠只读账号），Agent 能做的变更只剩一种：  
**把查询结果固化成新数据集**（写磁盘 + 改注册表）。围绕这一件事做了三层，而不是给  
所有工具都加确认——全都拦等于没拦，用户点两次「同意」之后就会开始闭眼点。

| 层  | 做什么                                   | 位置                   |
| -- | ------------------------------------- | -------------------- |
| 分级 | `WRITE_TOOLS` 集合判断读 / 写，只拦写           | `hitl.risk_of`       |
| 提案 | 拦下时不执行，只登记：SQL、目标名、影响面、可否回滚           | `hitl.ApprovalStore` |
| 执行 | 批准后才跑 SQL → 生成 CSV → 登记数据集（**不自动切换**） | `hitl.execute`       |

图上的暂停点是 `gate` 节点，位于 `agent` 与 `tools` 之间：

```
START -> agent --(有 tool_calls)--> gate --(只读/已批准)--> tools --> agent
                \--(无 tool_calls)--> END   \--(拒绝/拦截)--> agent
```

只读调用直接放行；变更类调用执行 `interrupt()`，前端拿到  
`status: awaiting_confirmation` 与一张确认卡（目标名、影响面、回滚方式、待执行 SQL），  
点「批准」调 `POST /agent/resume` 继续，点「拒绝」则作废并让模型换个说法。

三个刻意的设计（面试高频追问都在这）：

1. **工具本身永远不写**。`save_as_dataset` 被模型调用时只返回「已登记，等确认」，  
   真正写入只发生在确认之后的执行函数里。即使有人绕过图直接调工具，也改不了状态。
2. **提案去重**。LangGraph 的恢复语义是「节点从头重跑」，不去重的话用户每点一次确认，  
   库里就多一条一模一样的提案。`ApprovalStore.create` 按 `thread + tool + sql` 幂等。
3. **一次确认只授权一个动作**。同一批里如果有多个工具调用，批准后只执行需要确认的那个，  
   其余回 `skipped` 让模型重发，避免「点一次同意，写了三张表」。

前端在「Agent 实验室」里直接渲染确认卡，`offline` 下不显示（因为 Agent 本身不可用）。

### 3.4 长期记忆：摘要 + 偏好（`app/memory.py`）

上下文会越聊越长，同一件事也会反复说。两件事分开解：

| 层                | 解决什么     | 存什么                     | 上限          |
| ---------------- | -------- | ----------------------- | ----------- |
| 摘要 `summary`     | 历史太长放不下  | 一行一条「问｜表｜状态」            | 12 行，超出丢最早的 |
| 偏好 `preferences` | 反复交代同一件事 | 键值对：金额单位、默认维度、数据口径、时间范围 | 不设上限        |

**只从显式表达里抽偏好**：必须有「以后 / 默认 / 一律 / 每次 / 记住」这类线索词才记。  
早期版本直接从「按品类统计销售额」里抽「默认维度=品类」，结果一次性的分组需求被当成  
长期约束，下一轮问「按城市」时两个偏好打架。宁可少记，不要记错。

压缩时机在每轮落库之后（`service.record`）：`ConversationStore` 只保留最近 N 轮原文，  
被挤出去的内容先压进摘要，否则「上次那个口径」就真丢了。

注入方式是**每次调用模型时现拼**系统提示词——记忆按 `thread_id` 变化，不能在建图时  
固化一次。这一层不用第二个模型：规则可复现、离线可跑、能写测试；接了大模型只换  
`compact` 的实现，接口不变。

### 3.5 轨迹评测：不看答案对不对，先看过程对不对（`app/agent_eval.py`）

端到端评测只回答「结果对不对」，而 Agent 的失败模式在过程里：该查字段却直接瞎写、  
一个问题翻 8 次表、反复被护栏挡回还在重试、只读问题却去调变更类工具。

评测用例标注的&#x662F;**「期望用到哪些工具」**，不是「必须一模一样的调用序列」——序列有很多  
种正确写法，工具集合是稳定的，按序列严比对会把正确行为判成错。

| 指标                        | 含义     | 怎么算                                  |
| ------------------------- | ------ | ------------------------------------ |
| `tool_selection_accuracy` | 过程合规率  | 必要工具都用到、没碰禁用工具、轮次未超限的用例占比            |
| `avg_steps`               | 平均决策轮次 | 每条轨迹里模型发起决策的次数均值                     |
| `invalid_call_rate`       | 无效调用率  | 工具结果 `blocked` / `error` 的次数 ÷ 总调用次数 |
| `tool_distribution`       | 工具使用分布 | 每个工具被调用的次数，用来看是否过度依赖某个入口             |

`POST /evaluate/agent` 跑内置 8 条用例。`offline` 没有模型，**如实返回 `available: false`**，  
不把「没跑」算成 0 分——那会把不可用误报成很差。打分逻辑是纯函数，测试用注入  
`runner` 的方式验证，不依赖网络。

### 3.6 评测集外置：标注是数据，不是代码（`eval/` + `app/eval_set.py`）

上一版的用例写死在 `evaluate.py` 里，绑的是内置 5 张表的样例库。换成 38 张表的  
`retail_bi` 之后，标注里的 `orders` / `products` 在新库根本不存在，`/evaluate` 必然 0 分——  
**评测集绑死在代码里，换数据集就一定失效**。

现在三层标注各一个 JSONL，一行一个用例，跑批只读文件：

| 文件                            | 层        | 一条用例长什么样                          |
| ----------------------------- | -------- | --------------------------------- |
| `eval/golden_retrieval.jsonl` | 召回       | 问题 → 必须命中的表（15 条）                 |
| `eval/golden_sql.jsonl`       | 端到端      | 问题 → 标准答案 SQL（18 条）+ 该被拦下的负例（3 条） |
| `eval/golden_agent.jsonl`     | Agent 过程 | 问题 → 必须 / 禁止调用的工具（10 条）           |

标准答案存 **SQL 而不是写死的数字**：换库不用重写标注，标准 SQL 自己跑出新的期望值；  
写法不同但结果相同（`BETWEEN` 还是 `>=`）也算对。

判分比的是**结果集**，不是 SQL 字符串。为了让「答对」不被误判成「答错」，做了五处归一化：  
列名不比；数值按 2% 容差；`39.33` 与 `0.3933` 视为同一个数；排名题允许多带 id 列（`subset` 模式）；  
无数据时返回 `NULL` 或 `0` 都算对。失败再归成四类——**执行失败 / 投影不符 / 结果集不符 / 口径分歧**，  
不混进一个准确率里。

```bash
python scripts/run_eval.py                  # 三层全跑
python scripts/run_eval.py --layer sql      # 只跑正确率
```

基线（`retail_bi` 38 表）：召回 `k≥5` 全命中 100%、MRR 0.967；端到端 **pass@1 66.7% → 纠错后 94.4%**  
（自纠 5/5 全部改对）；证据——SQL 实际引用的表覆盖标注要求 **18/18**，口径体检误报 0；  
安全拦截 3/3；Agent 工具选择 100%、平均 1.6 轮、无效调用 0%。

成本也一起量（`usage_metadata` 的真实回传，不是估算）：**平均 2.5 s / 4899 token 一次查询，  
其中输入 4795、输出只有 104**——钱几乎全花在把 schema 塞进提示词上。走自纠的题 token 是首轮的  
**1.95 倍**，所以自纠既是准确率的来源，也是成本的大头。实测过「降 `table_k` 省钱」这条路走不通：  
`k=5` 上下文只少 600 字，pass@1 反而从 66.7% 掉到 55.6%、平均调用次数从 1.2 涨到 1.3。  
真正的优化对象是每张表文档的长度和提示词缓存，不是表数量。

两个坑值得单独说：`sql-03` 我一开始因为标准 SQL 里写了 `ORDER BY`，就把「线上和线下分别是多少」  
标成有序题，模型返回顺序相反被判错——**`ordered` 要跟题意走，不跟标准答案的写法走**。  
`sql-09` 更严重：我按 `product_name` 分组，而同名 SKU 有多个，几个 SKU 被合并成一行，  
把正确的模型答案判成错，**错的是标注不是模型**。所以标准答案也要拿数据验一遍。

---

### 3.7 可观测：一次问答一棵树（LangSmith 或本地 JSONL，默认关）

**问题**：`trace_id` 只是个 12 位流水号。审计表能查到「问过什么、SQL 是什么、被没被拦」，
但查不到「这次为什么失败」——7 个节点各跑了多久、哪一次重写把错的救回来、token 花在选表
还是生成。跨请求的链路是断的。

**做法是双通道，不是只接一家**（`app/observability.py`）：

| 通道 | 开关 | 数据去哪 | 用在哪 |
|---|---|---|---|
| LangSmith | `LANGSMITH_API_KEY` + `LANGSMITH_TRACING=true` | 上传境外服务，LangGraph 节点自动成树 | 开发调试 / 面试演示 |
| 本地 JSONL | `BI_TRACE_LOG=data/traces.jsonl` | 只写本机文件，**一个字节都不外传** | 内网、客户库、离线复现 |
| 都不配（默认） | — | 不记录 | 生产默认，零开销 |

最小埋点只有三处，因为**执行和编排本身已经在 LangGraph 里**：

1. `bi.workflow` / `bi.react`——一次问答的根节点，记录问题、状态、SQL、行数、重试次数、token；
2. `sql.execute`——工作流与 ReAct 唯一的共同执行点，记录真实返回的行数与报错；
3. `attach()`——把 `run_id` 挂到返回体（`result["trace"]`），前端和审计表据此跳转或检索。

为什么不给每个节点都手写埋点：LangGraph 在图执行时会自己上报节点级 run，手写一遍是重复劳动，
而且容易和框架的父子关系打架。本地通道看不到节点级（只有显式 span），这是有意的取舍——
本地记录是为了「离线也能看一条时间线」，不是为了替代 LangSmith。

实测一条真实问答（本地通道，`scripts/show_trace.py` 打印）：

```
trace 0e718f0653d847bc   总耗时 1301.4 ms   span 2 个
● bi.workflow  [chain]  1301.4 ms
   status     ok
   attempts   0
   sql        SELECT COALESCE(SUM(o.net_amount), 0) AS 销售额 FROM fact_sales_order o JOIN dim_store s ...
   usage      4066 token / 1 次调用
   └─ sql.execute  [tool]  3.0 ms
      row_count  1
```

**如实边界**：LangSmith 免费档 1 个席位 / 每月 5,000 条 trace，Plus 39 美元每席每月；
trace 里包含提示词、SQL 和**查询返回的行**，所以客户数据不能直接开过去，企业版才支持自建；
国内直连不稳，常要代理。它记录「发生了什么」，**不判断「数对不对」**——正确性仍然只由
`eval/` 那三层评测回答。

---

## 4. RAG 设计：索引什么、存在哪、怎么检索

**RAG ≠ 向量数据库**。RAG 只规定「检索 → 增强 → 生成」，没规定用什么检索、存哪里。

**索引对象**：三层，**都不索引业务数据行本身**。

1. **表结构**（`sqlite_master` / `information_schema`）——有哪些表、哪些字段、什么类型；
2. **表间关系**——谁是「一」谁是「多」，JOIN 会不会放大；
3. **字段取值**——低基数文本列的可枚举值，如 `price.item` 有 `A4复印纸 / 签字笔 / 档案盒`。

第 3 层是实践倒逼出来的：只索引结构时，用户问「A4复印纸质量最好的是哪一个」，模型在  
上下文里找不到「A4复印纸」这个实体，只能按规则判越界——而它其实是 `price.item` 的取值，  
数据明明在库里。加了值域后，这类问题能正确落到 `WHERE item LIKE '%A4复印纸%'`。  
判据刻意保守：**单列不同取值 ≤ 20 且每个值 ≤ 32 字**才算枚举列，正文/描述/合同全文会被  
长度条件自动排除（实测 `chunk.content` 每条 100+ 字，不会被塞进索引）。

上游把每行数据塞进 Chroma，数据一多索引爆炸、还泄露业务数据，而且 Text2SQL 的瓶颈是  
「模型不知道有哪些表、GMV 怎么算、这个名称落在哪个字段」，不是「某笔订单多少钱」。  
因此索引条数只跟**表数 + 枚举列数**走，与行数无关。

**向量化**（`app/embeddings.py`，都实现 LangChain `Embeddings`）：

| 后端         | 实现                                                           | 适用              |
| ---------- | ------------------------------------------------------------ | --------------- |
| `hash`（默认） | 中英混合分词（英文词 + 中文单字 + bigram）→ md5 双投影 → L2 归一化                | 零 Key、断网、CI 可复现 |
| `openai`   | `OpenAIEmbeddings` 接百炼 `text-embedding-v3` / Ollama `bge-m3` | 真语义向量，同义表达泛化    |

`openai` 后端在 `embed_documents` 里按 `BI_EMBEDDING_BATCH_SIZE` 切批（百炼上限 10 条/请求），底层 `chunk_size` 同步压到该值；这是自建适配层而不是直接透传 SDK 的原因。

**混合检索（BM25 + 向量）**（`app/bm25.py` + `schema_store._hybrid_retrieve`）：

只靠向量有一个结构性问题：**表名、字段名、枚举值是精确词**，而语义向量倾向于把「表结构」  
类文档彼此拉近（它们确实长得像），精确词反而被淹没；哈希向量虽然偏字面，但长文档  
（`orders` 同时含字段、关系、取值）会靠词多挤占排名。

所以召回做两路，再融合：

| 路   | 实现                                                        | 强项           |
| --- | --------------------------------------------------------- | ------------ |
| 向量  | 余弦相似度（哈希或百炼）                                              | 同义表达、口语化问法   |
| 关键词 | 自研 BM25（Okapi，k1=1.5 / b=0.75，中文复用 `tokenize` 的单字+bigram） | 精确表名、字段名、枚举值 |

融合用 **RRF（Reciprocal Rank Fusion）**：`score(d) = Σ 1/(60 + rank_i(d))`。  
只取名次、不取原始分数，所以不需要在「余弦 0~~1」和「BM25 0~~30」之间调权重——这是  
Cormack 2009 的经典做法，也是工程上最不容易对小评测集过拟合的融合方式。

|                                                         |                                    |
| ------------------------------------------------------- | ---------------------------------- |
| 开关：\`BI_RETRIEVAL=hybrid                                | vector`（默认 hybrid）、`BI_RRF_K=60\`。 |
| 保留 `vector` 不是假开关，而是 A/B 基线与故障回退；`/evaluate` 会同时返回两路成绩。 |                                    |

**如实记录一个结论**：在当前表级检索 + 10 条用例、且默认哈希向量的条件下，  
hybrid 与纯向量打平（都是 `Recall@15 = 1.0`、`MRR = 0.9`）——因为哈希向量本身就是字面匹配，  
两路同质。换成百炼语义向量，两路都是 1.0，**已经顶到天花板，更测不出差异**；  
要证明互补得换更难的用例或更大的库，这一步没做。我没有为了让它「看起来更强」去调参或编数字。

顺带修掉一个**评测口径 bug**：原来把所有召回文档的 `tables` 摊平后取 `index`，  
而业务口径文档可能同时标注 `orders` 和 `stores`，字母序让 `stores` 变成「第 2 名」，  
哪怕命中的第一篇文档就在讲门店表。现在改成「目标表第一次出现在第几篇文档」，  
评测单位回到文档而不是表名——指标从 MRR 0.8 修正为 1.0，这是修 bug，不是模型变好。


### 检索粒度：表级 vs 文档级

上面那套混合检索解决的是「怎么排」，还有一个「排什么」的问题——两件事必须分开看。

文档级检索（`BI_RETRIEVAL_LEVEL=doc`）把表结构、字段取值、表关系、业务口径混在一个池子里  
排名，取前 `SCHEMA_TOP_K` 段。表少时够用，但有两个结构性毛病：

- 同一张表会占两个名额（结构文档和取值文档分都很高），真正的「每张相关表都有一份结构说明」反而不保证；
- 千张表的库有几万字 schema，`top_k` 调到 100 段也覆盖不到十分之一，上下文根本装不下。

表级检索（`BI_RETRIEVAL_LEVEL=table`，默认）改成「先选表，再展开」：

```
① 全量文档排名（还是向量 + BM25 + RRF，没换）
② 按表归并：一张表取它所有命中文档里最好的一次名次 → 一表一个候选位
③ 取前 SCHEMA_TABLE_K 张（默认 15）
④ 展开：选中表的结构文档必带 → 业务口径独立预算 → 字段取值与表关系填空
⑤ 总字数卡在 SCHEMA_CONTEXT_CHARS（默认 8000）
```

第 ② 步是关键：口径文档「销售额与 GMV 口径」标注了 `orders`，是很强的表信号；  
只在结构文档里选表时，`customers` 这种「什么字段都有」的表反而容易排第一。

**踩过的一个接线 bug**：图里的检索步写死了 `top_k=4`，而表级下 `k` 的含义是「选几张表」，  
于是默认的 15 张从未生效——零售库 5 张表只能选到 4 张。去掉这个多余参数、让 `k` 跟着粒度走  
之后才真的按 `table_k` 选（`tests/test_graph.py::test_retrieve_step_lets_retrieval_level_decide_k` 锁住）。

口径用**独立预算**（总预算的 25%），因为它最容易在排名里被结构文档挤掉——被挤掉的后果是  
模型按字面算数，结果不报错但偏大。

实测（同一份 60 张表的库、同一组问题）：

| 粒度                  | 进上下文的文档 | 覆盖表数 | 字数    |
| ------------------- | ------- | ---- | ----- |
| doc（`top_k=4`）      | 4 篇     | 3 张  | 约 900 |
| table（`table_k=15`） | 31 篇    | 15 张 | 5227  |

召回评测（10 条标注集，百炼语义向量）：表级 `Recall@15 = 1.0`、`MRR = 1.0`，  
且排第一的是**表**而不是文档——这个口径比文档级更严，因为它要求选表本身是对的。  
换成 38 张表的 `retail_bi`（15 条标注、`eval/golden_retrieval.jsonl`）则是 `k=5` 起全命中 100%、  
`MRR = 0.967`（一条品牌题的首命中排到第 2）——**指标要连着数据集一起说**，跨库比大小没有意义。  
换成零依赖的本地哈希向量则是 `Recall@15 = 1.0`、`MRR = 0.9`（两条 `products` 问题被  
`order_items` 抢到第一，它既命中商品名又命中数量字段）——**同一个系统换个向量模型会差 0.1，  
所以指标必须连配置一起报**。

顺带修掉两处会「静默骗模型」的问题：

- **过期口径**：口径块声明了「涉及表：xxx」，但当前库里一张都对不上（换了库、口径没换）时，  
  原来会退化成「挂到第一张表上」，现在直接丢弃并在 `rebuild()` 的 `stale_notes` 里留痕；
- **参考表**：回答末尾的「参考表」原来列出所有选中表（表级下有十几张），现在只列 SQL  
  里真正用到的表。

|                                                             |                                                        |
| ----------------------------------------------------------- | ------------------------------------------------------ |
| 开关：\`BI_RETRIEVAL_LEVEL=table                               | doc`、`SCHEMA_TABLE_K=15`、`SCHEMA_CONTEXT_CHARS=8000\`。 |
| `table` 是生产默认，`doc` 保留作对照与回退；`/evaluate` 不传 `k` 时按当前粒度取默认值。 |                                                        |

**向量库**（`app/vectorstore.py`，都实现 LangChain `VectorStore`）：

| 后端           | 实现                                                                       | 特点                                      |
| ------------ | ------------------------------------------------------------------------ | --------------------------------------- |
| `sqlite`（默认） | 自研 `SQLiteVectorStore`，`vectors(namespace, doc_id, text, metadata, vec)` | 持久化、按数据集 namespace 隔离、可增量重建、零新依赖        |
| `memory`     | LangChain `InMemoryVectorStore`                                          | 进程内存，重启即丢                               |
| `chroma`（可选） | `langchain-chroma` + `_ChromaStore` 薄适配（一个数据集一个 collection）              | 需要额外安装；带 onnxruntime / grpcio 等重依赖与默认遥测 |

`build_schema_store()` 是唯一装配点：换 embedding / 换向量库只改这一处，检索、评测、  
图编排代码一行都不用动。

**想用 Chroma**（默认不装，装完切一个环境变量即可）：

```bash
pip install langchain-chroma
# .env 里改一行：BI_VECTOR_BACKEND=chroma
```

没装却把后端设成 `chroma` 时，会抛一条带安装命令的报错，而不是裸的  
`ModuleNotFoundError`；后端名拼错（如 `faiss`）则回退到 `sqlite`，并在 RAG 后端信息里  
写明 `requested` 与回退原因，不静默降级。

**为什么 22 条文档不用独立向量数据库服务**：22 × 256 维 ≈ 5632 个 float、约 44 KB，  
暴力余弦是微秒级，上 HNSW / IVF 属于过度工程。但「索引不持久、不能增量、不能隔离」  
确实是短板，所以补了 SQLite 持久化层。

**量化评测**：`/evaluate` 给表级 `Recall@15 = 1.0`、`MRR = 1.0`（10 条标注集，混合检索；  
`k` 的含义随粒度变，`doc` 级则是 `Recall@4`），并返回 `retrieval_compare` 两路对照；  
38 张表的 `retail_bi` 用外置标注集跑（`scripts/run_eval.py`），召回上 `k=5` 起即全命中 100%；  
但**降 k 并不省钱**：上下文从 7489 字只降到 6468 字，pass@1 却从 66.7% 掉到 55.6%，  
省下的 token 被多出来的一轮自纠吃回去了；`/evaluate/embeddings` 扫描 64/128/256/512 维  
哈希向量与当前生产后端，产出可对比的 Recall@k / MRR 表，配了语义 embedding 后即形成  
「哈希基线 vs 语义向量」的真实对比。

---

## 5. 数据导入：从固定样例库到完整系统

`app/ingest.py` + `/datasets*` 接口让系统能接入自己的数据：

```
上传 CSV/JSON → 标识符正则白名单校验 → 类型推断 → 建独立可写 SQLite 库
             → 写业务口径 notes.md → 注册 manifest → 自动激活
             → 热重建 BIRuntime / SchemaStore / 白名单 / DataCatalog / ReAct Agent
             → 清空查询缓存（不同数据集结果绝不复用）
```

四条设计原则：

1. **分析库只读、导入库可写，物理隔离**：查询链路始终用 `mode=ro`，导入接口不会污染在线路径
2. **标识符白名单**：表名/列名必须匹配 `^[A-Za-z_][A-Za-z0-9_]*$` 才拼进 DDL，防 CSV 头注入
3. **按数据集 namespace 隔离向量**：切换时旧向量留在库里，切回不必重算；`rebuild` 只清当前 namespace
4. **口径文档可编辑**：`POST /datasets/{id}/notes` 保存后触发 RAG 索引热重建

导入后 offline 生成器会感知当前库白名单：零售专用规则引用了不存在的表时自动跳过，  
降级为对该库第一张表的通用 `SELECT * ... LIMIT 10`，**不会产出被拦截的幻觉 SQL**。  
要针对新数据集做精确的自然语言分析，需 `BI_MODE=live` 接真模型（或自行补规则模板）——  
这一点在面试里要主动说明。

### 5.1 异构数据集 live 实测（DeepSeek + 百炼真 Key）

用两个**结构完全无关**的数据集实测「不一样的数据结构能不能搜到、能不能问对」：

| 数据集   | 格式 / 列                                          | 语义检索（百炼，余弦）                           | DeepSeek 生成的 SQL                                                             | 结果                    |
| ----- | ----------------------------------------------- | ------------------------------------- | ---------------------------------------------------------------------------- | --------------------- |
| 员工考勤  | CSV：`emp_id/name/dept/checkin/hours`            | 「部门平均工时」命中 `hours 为当日工时…`，0.6892      | `SELECT dept, AVG(hours) FROM attendance GROUP BY dept`                      | 市场 7.5 / 研发 8.75      |
| 设备传感器 | JSON：`device_id/ts/temperature/humidity/status` | 「设备平均温度」命中 `temperature 为摄氏度…`，0.6361 | `SELECT device_id, AVG(temperature) FROM sensor_readings GROUP BY device_id` | D-1 23.65 / D-2 25.75 |

- **能搜**：每条索引绑定数据集 `namespace`，导入后白名单热更新为单表；切回旧数据集时  
  向量仍在（二次检索「工时」0.7447），`namespaces()` 同时列出 builtin / A / B 互不串。
- **能问**：live 模型读的是**当前数据集**的 schema + 口径，不是零售模板；泛问题  
  「数据概况」会自动生成针对当前表的聚合 SQL，没有被越界兜底误伤。
- **能自主选工具**：ReAct 路径在传感器库上自主调用  
  `list_tables → describe_table → run_readonly_sql`，system prompt 也注入当前可用表。

实测还暴露并修掉两个缺陷（都有 `tests/test_out_of_scope.py` 回归测试锁住）：

1. **prompt 零售硬编码**：原来写死「零售数据分析师」「GMV」「`status='已完成'`」，  
   导致在传感器库问「一共有多少订单？」时模型把零售口径硬套到 `sensor_readings`，  
   返回看似正常的 `0`。现在 `LiveSQLGenerator` 感知 `allowed_tables`，零售专属口径  
   **只在含 `orders` 表时注入**；问题涉及当前库不存在的业务对象时模型输出  
   `OUT_OF_SCOPE`，`graph.py` 的 `validate` 节点直接 `reject`（不进自纠回环），  
   返回 `blocked` 与明确原因。ReAct 的 system prompt 同样动态注入当前表。
2. **删除数据集留孤儿索引**：`delete_dataset()` 以前只删目录和 manifest 记录，  
   向量库里的 namespace 一直留着。现在同步调用 `delete_namespace()`；  
   历史累积的 124 个孤儿 namespace 已清理（向量库 2.10 MB → 0.14 MB）。

---

### 5.2 直连 MySQL（推荐主路径）

导入是「没有库权限时的降级方案」，直连才是生产用法：**不搬数据，只搬说明书**。

```
填连接信息 → 测试连接（版本 / 库 / 账号是否只读 / 表清单）
           → 注册为数据集（只存连接 + 口径，不落一份数据副本）
           → 读 information_schema（表、字段、类型、COMMENT）
           → 探测表关系（声明外键 + 命名推断 + 真实数据验证）
           → 建索引（每表一条结构文档 + 一条字段取值文档 + 一条关系文档 + 一条同名字段冲突文档）
           → 切换过去即可提问，查询实时打到远端库
```

`app/datasource.py` 把「读结构 / 探关系 / 语法预检 / 只读执行」抽成统一接口，  
`SQLiteSource` 与 `MySQLSource` 两个实现，上层问答链路一行不用改：

| 能力    | SQLite（文件导入）                          | MySQL（直连）                                  |
| ----- | ------------------------------------- | ------------------------------------------ |
| 读表结构  | `sqlite_master` + `PRAGMA table_info` | `information_schema.TABLES/COLUMNS`（含字段注释） |
| 只读保障  | `file:xxx?mode=ro` 物理只读               | 会话 `READ ONLY` 事务 + 建议 `GRANT SELECT` 只读账号 |
| 语法预检  | `EXPLAIN QUERY PLAN`                  | `EXPLAIN`（不执行）                             |
| 关系来源  | 命名推断 + 数据验证（可人工覆盖）                    | 外键声明优先，其次日志统计，最后命名推断（可人工覆盖）                |
| 数据新鲜度 | 导入时的快照                                | 实时                                         |
| 规模限制  | 单次 5 MB / 5000 行                      | 无（不搬数据）                                    |

**表关系有五条来源，优先级从高到低：人工声明 → 建表语句 → 真实外键 → 历史 SQL 统计 → 命名推断。**  
上层写过同一个字段对之后，下层只往上叠加证据（支持次数），不再另立一条关系：

| 来源              | 从哪来                                          | 证据强度             | 上传方式                                      |
| --------------- | -------------------------------------------- | ---------------- | ----------------------------------------- |
| `manual` 人工声明   | 手写「子表.字段 -> 父表.字段」，一行一条                      | 已确认              | `POST /datasets/{id}/relations`（或数据集页输入框） |
| `ddl` 建表语句      | 上传的 DDL 里的 `FOREIGN KEY (a) REFERENCES t(b)` | 已确认              | `POST /datasets/{id}/ddl`                 |
| `foreign_key`   | 库里真有的外键约束（MySQL / SQLite 都能读）                | 已确认              | 自动                                        |
| `log` 日志统计      | 审计库里**跑成功过**的 SQL，统计哪两列被 `ON` 连过多少次          | 次数 ≥5 已确认，≥2 较可信 | 自动（`BI_RELATION_LOG_MIN_SUPPORT` 调门槛）     |
| `inferred` 命名推断 | `*_id` 列 → 同名/单数化父表 → 真查数据验证                 | 孤儿率 0 较可信，否则待确认  | 自动                                        |

名字猜不出来的库（业务 MySQL、Hive、ClickHouse 普遍没有外键）就靠前四层兜：  
自己写几行、扔一份建表语句，或者等历史 SQL 攒够样本。三条路都不需要改代码。

日志统计的两个关键判断：

- **只取当前数据集、`status='ok'` 的 SQL**：审计表带 `dataset` 列（老库打开时自动补列，历史行按空值兼容），  
  被拦下的、语法错的连表名都不一定对，不能当证据；
- **方向靠「这一列在各自表里唯不唯一」定**：唯一的一侧是父表，会重复的一侧是子表。  
  比「平均子行数 > 1」可靠——反向测平均子行数时两边都会大于 1，方向会判反。

同一条关系被两个来源指向相反方向时不静默取舍，而是记一条「方向冲突」提示（`/config` 与数据集详情可见），  
例如人工写了 `orders.id -> order_items.order_id`、建表语句写着反方向——这种不一致本身就是值得人看一眼的事实。

命名推断还是原来的三步：看 `*_id` 列 → 找同名/单数化的父表 → 真查一遍数据  
（外键值是否都能在父表命中、一个父对应几条子、父子覆盖率多少）。在 `sakila` 上探出 **22 条关系**，耗时 0.32s：

```
country.country_id ← city.country_id：一对多，1 条 country 约对应 5.5 条 city
customer.address_id → address.address_id：多对一；603 条 address 只有 599 条被引用，
                                            INNER JOIN 会丢掉 4 条
```

实测数字（本机 MySQL 8.0.46 / `sakila` 16 张基表）：

| 指标        | 结果                                                |
| --------- | ------------------------------------------------- |
| 连接复用后单条查询 | 8 ms（未复用时约 300 ms，每次建连成本）                         |
| 索引文档      | 21 条（16 表结构 + 4 字段取值 + 1 关系），与行数无关                |
| 关系探测      | 22 条 / 0.32 s（`EXISTS` 子查询改 `LEFT JOIN` 前是 6.5 s） |
| 装配总耗时     | 冷启约 4.5 s（含百炼首次 embedding），热启约 1.5 s              |
| 密码外泄      | 无：列表/详情一律 `_redact()`，只回 `has_password`           |

前端「数据集管理」新增 **连接数据库（MySQL 直连）** 面板：填完点「测试连接」先看  
版本、表数、账号是否只读，再点「连接并激活」。只读检测基于 `SHOW GRANTS`，  
读写账号会显式提示改用 `GRANT SELECT`。

直连路径的现网实测（本机 MySQL 8.0.46，库 `shouxie`，4 张表：`chunk` / `doc` / `lwy` / `price`）：

| 项目                           | 结果                                                                                         |
| ---------------------------- | ------------------------------------------------------------------------------------------ |
| 装配（读元数据 + 探关系 + 建索引 + 百炼向量化） | 4.97 s，索引文档 10 条（4 结构 + 3 取值 + 1 关系 + 2 口径）                                                |
| 关系探测                         | 1 条：`doc.id` 一对多 `chunk.doc_id`（该库没有任何声明外键，靠命名 + 数据验证得出）                                   |
| 关系证据分层                       | 实测审计库 500 条历史 SQL → 挖出 3 个字段对；零售库上 `order_items.product_id → products.id` 支持 41 条、置信度「已确认」 |
| 取值命中                         | 「A4复印纸买了多少」→ `price.item` 的取值文档命中 → `WHERE item LIKE '%A4复印纸%'`，返回 3150 件                  |
| 跨表                           | 「每个文档有多少个片段」→ `doc LEFT JOIN chunk ON chunk.doc_id = doc.id`，5 个文档 / 26 个片段全对              |
| 检索耗时                         | 表级检索 135~240 ms（含一次百炼 embedding 请求）                                                        |

**38 表零售库压测（MySQL 直连）**：为验证「表多、关系密、口径复杂」的真实场景，  
`scripts/seed_mysql_demo.py` 会在本机 MySQL 里建一个 `retail_bi` 演示库（可重复执行）：

```
python scripts/seed_mysql_demo.py --reset   # 建库 + 38 张表 + 8.4 万行，约 30 秒
```

| 项目 | 结果                                                      |
| -- | ------------------------------------------------------- |
| 规模 | 38 张基表（16 维度 + 14 事实 + 8 运营），84,244 行，表/字段全中文 COMMENT   |
| 关系 | 61 条声明外键，全部 `foreign_key` 来源、全部「已确认」，无一条靠命名猜            |
| 索引 | 78 条文档（38 结构 + 31 字段取值 + 关系/口径/指标），与行数无关                |
| 装配 | 热重建 5.6 s（含百炼 8 批 embedding），检索为表级 top-15               |
| 问答 | 10 个多表问题 10/10 通过，生成 SQL 回放 MySQL 结果一致                  |
| 自纠 | 本轮 10 题里 5 题首轮被「意图-语句一致性」拦下（缺 ORDER BY / LIMIT N），重写后通过 |

这轮压测修掉三个真问题，都不是靠调参糊过去的：

1. **chroma 后端启动即崩**：`langchain-core 1.x` 把 `from_texts` 列为抽象方法，  
   `_ChromaStore` 没实现就 `TypeError` 无法实例化；补上标准构造后恢复。
2. **Top N 只算不排**：模型会写出没有 `ORDER BY` 的 SQL，`LIMIT 200` 一兜底就变成  
   「随便 200 行」。`validate` 节点新增 `intent_check`：问「前 N / 排名 / 最高」却无排序，  
   判为可恢复的生成质量问题，带原因进 `revise` 回环，而不是直接执行。
3. **比率被 JOIN 放大**：把退货表与订单表同时挂在门店上直接 JOIN，两张明细表笛卡尔放大，  
   退货率从 3% 变成 36%。提示词加了「分子分母各自聚合」约束，口径文档补了标准 SQL 骨架；  
   这类错误不报错、只答错，是最该在演示里主动讲的反面案例。

---


### 5.3 聚合口径风险：防止一对多 JOIN 把金额算重

Text-to-SQL 最危险的不是报错，是**不报错但答错**。实测同一个库、同一批数据：

```sql
-- 危险：film 是「一」方，inventory 是「多」方，rental_rate 被复制 4.78 倍
SELECT SUM(f.rental_rate) FROM film f JOIN inventory i ON i.film_id = f.film_id;
-- 13517.19  ← 错

SELECT SUM(f.rental_rate) FROM film;   -- 2980.00  ← 对
```

`app/sql_risk.py` 不靠「跑完看看数对不对」（机器判断不了对错），而是**用关系图校验 SQL**：

1. 解析出主表、被 JOIN 的表、所有 `SUM/AVG/COUNT`；
2. 判断被聚合字段属于「一」方还是「多」方；
3. 若属于「一」方、且 SQL 关联了它的「多」方 → 判 `high`，给出改写建议；
4. 顺带检测三类**丢行与歧义**：父表行没有子记录（INNER JOIN 丢行）、**子表外键为空的行走 JOIN 后整条消失**、同名字段歧义（`amount` 在两张表都有）。

**关键点：判定不看行数。** 因为膨胀和丢行会互相抵消——12 行订单 JOIN 明细后反而只剩 11 行，  
任何「行数变多就是膨胀」的检测都会漏报。

警告通过两条路径给到用户：回答正文追加一段提示，前端结果页再单独渲染一个风险卡片  
（含每条警告的建议写法）。它不拦结果，只把风险摆出来。

**第二条丢行规则：外键为空的行（`null_foreign_key_loss`）。** 上面那条只看「父表有多少行
没有子记录」（覆盖率），而散客单的问题方向相反——**子表的外键列本身是 NULL**，JOIN 条件
永远匹配不上，INNER JOIN 必然把它整条丢掉。旧实现实测给的是 `none`，属于漏报，现已补上。
先用四个条件筛掉不该报的，最后再真数一遍（缓存，不反复扫表）：

| 条件 | 为什么 | 代价 |
|---|---|---|
| 关系是一对多，且两张表都出现在 SQL 里 | 只看真正被关联的那条边 | 读内存里的关系数组，0 成本 |
| 外键列名在子表里真实存在 | 关系可能是按 `xxx_id` 猜出来的，不能凭猜下结论 | 读元数据 |
| 元数据里这一列**可空** | 标了 NOT NULL 的列不可能有空值，不必去数 | 读元数据，省一次全表扫 |
| JOIN 真的会丢掉它（INNER 两侧、或 LEFT 的右侧） | `FROM 子表 LEFT JOIN 父表` 会保留，不能误报 | 解析连接方向 |
| 实际执行一次 `COUNT(*) WHERE 列 IS NULL` | 可空不等于有值，必须数 | 首次 3.3 ms，之后命中缓存 0 ms |

在本项目的 38 表库上实测：

| 故意写成 | 空值行数 | 判定 |
|---|---|---|
| `fact_sales_order JOIN dim_customer`（散客单） | 3,337 行（27.8%） | `medium`：27.8% 的订单会被丢掉，销售额偏小 |
| `fact_sales_order JOIN dim_employee`（线上单） | 6,741 行（56.2%） | `medium`：一半以上的订单没有导购 |
| 改成 `LEFT JOIN` | — | `none`，不误报 |
| `JOIN dim_store`（`store_id` 是 NOT NULL） | — | `none`，元数据阶段就排除，连数都不数 |

**怎么定位到错在哪。** 告警文案是拼出来的，不是让模型自己描述：`表名 + 列名 + 空值行数 +
占比 + 哪张表会被丢 + 改法`，例如「`fact_sales_order` 有 3,337 行 `customer_id` 为空，占该表
27.8%，这些行在关联 `dim_customer` 时永远匹配不上」。拿到这句话就能直接复制那一条
`COUNT(*)` 去库里复核，不用猜测。缓存按「数据源 + 表 + 列」存，同一次会话里问十遍只数一次；
数据变了要重启或切换数据集，因为缓存的是历史事实，不是实时值。

---

### 5.4 值域索引：为什么「问具体物料名」会被判越界

**现象**：库里 `price` 表明明有 `A4复印纸`，问「A4复印纸质量最好的是哪一个」却返回  
`OUT_OF_SCOPE`（已拦截，未执行该 SQL：当前激活的数据集不含回答该问题所需的表）。

**原因**：索引里只有「表长什么样」，没有「表里有什么值」。模型看到问题里的 `A4复印纸`，  
在上下文的字段名、表名里都找不到这个词，只能按「问题涉及当前库之外的对象」处理。

**修法**三层，缺一不可：

| 层    | 做法                                                                                  |
| ---- | ----------------------------------------------------------------------------------- |
| 索引   | 增一层**字段取值**：低基数文本列的 distinct 值写进独立文档（`price.item` → A4复印纸 / 签字笔 / 档案盒）              |
| 提示词  | 把「具体名称通常是某字段的取值，命中就用 `WHERE 字段 LIKE '%名称%'`」写成规则；`OUT_OF_SCOPE` 只在表名、字段名、取值都对不上时才允许 |
| 结果回填 | 轨迹截断不能影响 `/query` 的 rows（见下）                                                        |

**判据刻意保守**：单列不同取值 ≤ 20 且每个值 ≤ 32 字才算枚举列。正文/描述/合同全文会被  
长度条件自动挡掉——实测 `chunk.content` 每条 100+ 字，没有被塞进索引；`film.title` 有  
1000 种取值，也不会进。

**另一个必须诚实的地方**：`A4复印纸` 遇到了，但「质量」这个字段不存在。系统现在不会因此  
拒答，而是查出该物料的全部记录（8 条，单价 19.5～22.8），并在回答里明确写「本表没有质量  
字段，无法判断质量最好，以下为单价参考」。**能查到 ≠ 编一个字段出来。**

**顺带修掉的一个自相矛盾**：ReAct 的 `tool_result` 为了前端展示截到 800 字，`/query` 又拿  
这份截断文本去 `json.loads`，解析必然失败 → rows 永远是空，而 answer 里模型却照着真实数据  
列了 5 行。现在 Agent 额外返回一份未截断的 `sql_result`，展示与取数分开  
（`tests/test_react_result.py` 锁住）。

### 5.5 值域采样的 N+1：从「表数 × 列数」次往返降到「表数」次

值域文档好用，但最初的取数方式是典型 N+1：**每张表、每个候选文本列发一条 `GROUP BY`**，  
外加每表一条 `COUNT(*)` 判断要不要抽样。表一多就崩：

| 规模                  | 旧实现往返      | 旧实现耗时                                     |
| ------------------- | ---------- | ----------------------------------------- |
| 200 张表 / 每表 6 个文本列  | **1400 条** | 6.5 s（本地 SQLite）；模拟 3 ms 网络往返时 **13.3 s** |
| 1000 张表 / 每表 3 个文本列 | 约 3000 条   | 远程库上一分钟以上                                 |

改法只有两条，但都很划算：

1. **一表一条 SQL**：`SELECT SUBSTR(列,1,40), ... FROM 表 LIMIT 5000`，把样本行取回本地数。  
   判定枚举列只需要「不同取值 ≤ 20 且每个值 ≤ 32 字」，样本足够；`SUBSTR` 截断保证正文列  
   不会把网络和内存打满（正文列前 40 字就超长，直接整列排除）。
2. **多表并发**：8 路线程，各用各的连接；单表失败只丢该表的值域文档，不影响索引构建。  
   顺带把 MySQL 的会话级 `SET ... READ ONLY` / `MAX_EXECUTION_TIME` 改成「每条连接设一次」，  
   不再每条 SQL 前都发两遍。

结果：**200 张表从 1400 条 / 13.3 s 降到 200 条 / 4.0 s（3.3 倍）**，且往返次数与列数**无关**。  
换实现不换答案——内置零售库 5 张表、MySQL 采购库 4 张表上，新旧采样的列集合与取值集合逐个比对完全一致  
（`tests/test_value_sampling_scale.py` 6 项锁住：一条 SQL/表、列数翻倍不增往返、与旧算法答案一致、  
并发=串行、坏表隔离、正文与凭据列仍排除）。

**取舍要说清**：基数判断落在样本上，理论上可能把高基数列误判成枚举列（样本里恰好只出现 ≤20 种）。  
代价只是多一条召回不准的文档，不会算错数；而且旧实现对大于 5 万行的表本来就是抽样。

### 5.6 基数超上限的列：从「整列丢掉」改成「留一句声明」

5.4 那条「≤20 种才算枚举列」有个副作用：**超了就把整列扔掉**。在 38 表的 `retail_bi` 上量了一下：

| 分档 | 列数 | 后果 |
| --- | --- | --- |
| ≤12 | 51 | 完整收录，最好用 |
| 13~20 | 6 | 建了文档，但只写前 12 个（`store_name` 有 20 家门店，只列 12 家） |
| >20 | 18 | **一个字都不建**（`product_name` 60 种、`customer_name` 299 种） |

丢掉的不只是召回信号，还有一个更隐蔽的东西：**模型没法判断「这个名称到底存不存在」**。  
问「青岛未来城店 11 月销售额」（库里没有这家店），它照样写 `LIKE '%青岛未来城店%'`，  
聚合函数再兜一个 0，最后交出一句「销售额 = 0」——用户看到的是数字，不是「没这家店」。

改法是**换写法，不是提高阈值**。把值域采样结果从「列名 → 取值列表」升级成「列名 → 值域画像」，  
按列的性质分四类（`ValueProfile`）：

| 类型 | 什么列 | 文档里写什么 |
| --- | --- | --- |
| `enum` | 取值少且短 | 逐个列出；**被 limit 截断时补一句「样本内共 N 种，此处列前 12 个」** |
| `high_card` | 名称类高基数（商品名、客户名） | 不列值，写「名称类字段，N 种取值，用 `LIKE '%名称%'` 查」 |
| `identifier` | 编码/单号（sku、门店编码） | 写「唯一编码，按等值匹配，**不要** LIKE」 |
| `long_text` | 正文/备注 | 写「长文本，不做枚举，不要拿它等值匹配」 |

编码类和名称类必须分开：一律说「这是名称列」会让模型对 `sku` 也写 `LIKE '%云织%'`，  
既走不了索引也可能串行匹配；注释里没有名称语义的高基数列（备注、JSON 串）干脆不写，纯噪音。  
实测全库只多出 16 条声明（5 条名称类 + 11 条编码类），值域文档 31 条共 8015 字，没有把索引撑大。

**光有声明不够**，因为答案由模板拼、不由模型写。所以 `summarize` 节点补一步回查：结果为空或全 0 时，  
把 SQL 里的 `col LIKE '%名称%'` 抽出来（`like_name_filters`），对每一条跑一次  
`SELECT 1 ... WHERE col LIKE '%名称%' LIMIT 1`，确认名称本身在不在：

| 情况 | 回查结果 | 输出 |
| --- | --- | --- |
| 有这家店，但该月没有订单 | 命中 | 照实说「销售额 = 0」 |
| 库里没有这个名称 | 未命中 | 「本库里查不到「青岛未来城店」这条记录（已回查确认），0 是名称没匹配上，不是数值为 0」 |

只在「结果为空/全 0」时才触发，探测出错就放弃结论（宁可少提示一句，也不给错误提示）。  
`tests/test_value_index.py` 12 项锁住：高基数列不再消失、编码/名称分流、截断要报总数、  
只回查确实不存在的名称、`LIKE` 片段里排除引号（探测 SQL 自己拼串，必须保证片段安全）。

### 5.7 业务规则文档与外部参考：页面上就能改，规则按数据集隔离

`search_docs` 查的是「怎么算」那类规则（退款算不算销售额、GMV 和销售额的差别），  
和表结构无关，所以它不进 RAG 索引，而是查询时现读文件。

**四条写入路径，写的是同一个文件** `data/knowledge/<数据集id>.md`：

| 方式 | 怎么做 | 什么时候用 |
| --- | --- | --- |
| 页面编辑 | 「数据集管理 → 详情」底部「业务规则文档」：直接改文本，或点「选本地 md / txt」导入整份文件 | 日常改一条规则 |
| 命令行 | `python scripts/upload_knowledge.py --dataset builtin --file rules.md` | 服务没起、想批量灌 |
| 接口 | `curl -X POST .../datasets/builtin/knowledge -d '{"text":"..."}'` | 服务在跑、想脚本化 |
| 直接丢文件 | 存成 `data/knowledge/builtin.md` | 手边有现成 markdown |

页面那个框先读一次 `GET /datasets/{id}/knowledge`，所以显示的是**当前真正生效的那份**：  
有专属文件亮「专属规则」，没有就亮「无专属 · 用全局兜底」并列出全局路径。  
这样不会出现「我明明填了、系统却没用」的错觉。清空按钮删掉专属文件、退回全局，带二次确认。

四条都不用改代码、不用重建索引：检索是查询时读文件，写完下一次提问就生效。

**为什么要按数据集隔离。** 规则跨库通用（「退款不计入销售额」对哪个库都成立），  
但口径会冲突：采购库里 `amount` 可能是含税价，零售那条规则套上去就是错的。之前只有一份  
全局 `faq.md`，导入采购数据后问「退货算不算业绩」，系统照样翻零售的规则，而且不报错。

现在的解析顺序是「专属 → 全局」，并且每条结果都带标记：

| 情况 | 返回 | 模型行为 |
| --- | --- | --- |
| 有专属文件 | `scope=dataset`，`source=<数据集id>.md` | 直接用 |
| 只有全局 | `scope=global` + 一句「未必适用于本数据集」 | 回答时说明依据来源，并提示确认口径 |

**外部参考也在页面上改**：`设置 → 外部参考数据`，按主题分块，可增删主题与条目、  
填「数据来源 / 更新日期 / 是否可能过期」。保存走 `POST /reference`，落到 `data/reference.json`。

不给一个整段 JSON 文本框，是因为这些值最终要拼进提示词，模型得知道「这个汇率是谁给的、  
哪天的」，来源和日期就得和值放在一起编辑；按行改也比整段 JSON 少一个写错括号的机会。

服务端照样再校验一遍（前端约束绕不过 curl）：主题名不能空、值必须是文字、单条 500 字以内、  
上限 50 个主题 / 10 万字。不合规返回 400 并指明是哪一条，**一个字节都不落盘** —— 半对的参考表  
比没有更危险：工具会照它回答，而且不报错。写盘用「临时文件 + 原子替换」，写到一半断电不会留下  
坏 JSON；文件缺失或写坏时回退代码内置值，`source` 里写明「已回退」，工具不会因为一个坏文件挂掉。

测试：`tests/test_knowledge_scope.py` 11 项（专属覆盖全局、两个数据集不串味、接口读写与 404、  
参考文件覆盖与坏文件回退）+ `tests/test_reference_api.py` 10 项（读改写回环、三种不合规输入、  
数字自动转文字、写完工具立刻读到新值、空主题被丢弃、目标目录不存在也能写）。

---

## 6. 目录结构

```
D:/rag
├── run.py                    PyCharm 一键启动入口
├── demo.py                   离线端到端演示（13 步）
├── verify_live.py            填 Key 后一键自检 DeepSeek + 百炼链路（5 环）
├── app/
│   ├── config.py             全环境变量配置（frozen dataclass）
│   ├── embeddings.py         HashEmbeddings / OpenAICompatEmbeddings / 工厂
│   ├── vectorstore.py        SQLiteVectorStore（LangChain VectorStore 实现）/ Chroma 适配 / 工厂
│   ├── schema_store.py       Schema RAG：索引、检索、rebuild、backend 元信息
│   ├── bm25.py               零依赖 BM25 + RRF 融合（混合检索的关键词一路）
│   ├── ingest.py             数据集导入、注册表、manifest、预览
│   ├── llm.py                离线规则 / live 模型 + revise 重写
│   ├── graph.py              LangGraph 七节点工作流 + 自纠错回环
│   ├── tools.py              7 个 StructuredTool（数据 / 文档 / 外部 / 变更四类，护栏内建）
│   ├── react_agent.py        bind_tools + ToolNode + gate 确认闸门的 ReAct Agent
│   ├── hitl.py               人工确认：工具分级、提议案、批准后执行
│   ├── memory.py             长期记忆：偏好键值 + 历史摘要压缩
│   ├── agent_eval.py         轨迹评测：工具选择 / 轮次 / 无效调用率
│   ├── sql_guard.py          五层 SQL 安全闸门 + 意图-语句一致性 + recoverable 判定
│   ├── db.py                 样例库、只读连接、HistoryStore
│   ├── service.py            服务层：编排所有组件、数据集热切换
│   ├── api.py                FastAPI 43 个接口 + 静态资源挂载
│   ├── stream.py             节点级 SSE 事件
│   ├── evaluate.py           Recall@k / MRR / 端到端准确率
│   ├── eval_set.py           评测集加载 + 结果集比对（容差 / 单位 / 投影 / 失败归因）
│   ├── benchmark.py          参数扫描基准评测
│   ├── catalog.py            数据字典（动态读元数据）
│   ├── audit.py              安全审计日志
│   ├── observability.py      可观测双通道：LangSmith（需 Key）/ 本地 JSONL span 树
│   ├── cache.py / conversation.py / viz.py / auth.py
├── web/                      免构建 ES Modules SPA（10 个视图 + 手写 CSS/SVG 图表）
├── tests/                    376 项 pytest（含 test_eval_set.py 判分回归、test_live_stack.py 假端点、test_out_of_scope.py 数据集隔离、test_sql_risk.py 聚合风险与空外键丢行、test_observability.py 追踪开关、test_knowledge_scope.py 规则文档隔离、test_reference_api.py 外部参考读写、test_value_index.py 值域索引、test_react_result.py 结果回填、test_agent_hitl_flow.py 图级暂停/恢复、test_value_sampling_scale.py 值域采样规模）+ frontend_smoke.mjs
├── eval/                     三层评测标注（retrieval / sql / agent 各一份 JSONL）+ 基线报告
├── scripts/seed_mysql_demo.py  38 表零售演示库建库灌数（MySQL 直连压测用）
├── scripts/run_eval.py       评测跑批入口（三层可单跑，产出 report.json）
├── scripts/show_trace.py     把本地 trace JSONL 打印成时间线树
├── scripts/upload_knowledge.py 命令行上传业务规则（服务没起 / 批量灌时用；页面也能改）
├── data/                     样例库 / 口径文档 / 业务规则 FAQ（knowledge/）/ 外部参考 reference.json（运行时库 gitignore）
├── .venv/                    项目自带虚拟环境（gitignore）
├── .env.example / requirements.txt / pytest.ini / .gitignore
├── LICENSE                   保留上游 MIT 署名
└── README.md
```

---

## 7. API 清单（43 个业务接口）

| 方法         | 路径                                     | 说明                                 |
| ---------- | -------------------------------------- | ---------------------------------- |
| GET        | `/`                                    | Web 控制台首页                          |
| GET        | `/health`                              | 健康、当前数据集、RAG 后端、Agent 模式           |
| GET        | `/config`                              | 运行参数与鉴权状态                          |
| POST       | `/query`                               | 主问答（自纠错工作流）                        |
| POST       | `/chat/stream`                         | 节点级 SSE 流式（含 `revise` 帧）           |
| GET        | `/result/{trace_id}`                   | 结果明细                               |
| GET        | `/history`                             | 查询历史                               |
| GET        | `/schema`                              | 表、白名单、RAG 后端                       |
| GET        | `/catalog`                             | 数据字典（可搜索）                          |
| GET        | `/metrics`                             | 指标（含拦截率、缓存命中率、RAG 后端）              |
| GET/DELETE | `/cache`                               | 缓存快照 / 清空                          |
| GET        | `/audit`                               | 安全审计事件                             |
| GET/DELETE | `/conversations`、`/conversation/{tid}` | 多轮会话                               |
| POST       | `/evaluate`                            | Schema 检索 + 端到端评测                  |
| GET        | `/benchmark`                           | `top_k × dim` 参数扫描                 |
| GET        | `/export/{trace_id}`                   | 结果导出 CSV                           |
| **GET**    | **`/datasets`**                        | **数据集列表 + 当前激活**                   |
| **POST**   | **`/datasets`**                        | **导入 CSV/JSON 并自动激活**              |
| **POST**   | **`/datasets/test-connection`**        | **MySQL 连接自检（版本/表数/账号是否只读）**       |
| **POST**   | **`/datasets/connect`**                | **直连 MySQL 注册为数据集（不搬数据）**          |
| **GET**    | **`/datasets/{id}`**                   | **详情、字段、预览、口径**                    |
| **POST**   | **`/datasets/{id}/activate`**          | **切换数据集（热重建 RAG）**                 |
| **DELETE** | **`/datasets/{id}`**                   | **删除（激活项自动回退内置库）**                 |
| **POST**   | **`/datasets/{id}/notes`**             | **更新口径并重建索引**                      |
| **GET**    | **`/datasets/{id}/relations`**         | **读人工声明的表关系（关系来源第一层）**             |
| **POST**   | **`/datasets/{id}/relations`**         | **保存人工声明并重建（优先级高于推断）**             |
| **GET**    | **`/datasets/{id}/ddl`**               | **读已上传的建表语句**                      |
| **POST**   | **`/datasets/{id}/ddl`**               | **上传建表语句并解析其中的外键（关系来源第二层）**        |
| **GET**    | **`/datasets/{id}/knowledge`**         | **读该数据集的专属业务规则（没有则 scope=none）**    |
| **POST**   | **`/datasets/{id}/knowledge`**         | **上传 / 清空专属业务规则，写完即生效（不建索引）**      |
| **GET**    | **`/reference`**                       | **外部参考（汇率/单位/节假日/税率）+ 来源与路径**    |
| **POST**   | **`/reference`**                       | **保存外部参考：结构校验后原子写盘，写完即生效**        |
| **GET**    | **`/rag`**                             | **embedding / 向量库配置、带分数召回样例**      |
| **POST**   | **`/evaluate/embeddings`**             | **embedding 策略对比（Recall@k / MRR）** |
| **GET**    | **`/agent/status`**                    | **ReAct 可用状态与工具清单**                |
| **POST**   | **`/agent/chat`**                      | **ReAct 问答 + 完整决策轨迹**              |
| **POST**   | **`/agent/resume`**                    | **人工确认回执：批准 / 拒绝被暂停的写操作**          |
| **GET**    | **`/agent/pending`**                   | **当前待确认的提案列表**                     |
| **POST**   | **`/evaluate/agent`**                  | **轨迹评测：工具选择 / 轮次 / 无效调用率**         |
| **GET**    | **`/memory/{thread_id}`**              | **长期记忆快照（偏好 + 摘要 + 提示词块）**         |
| **POST**   | **`/memory/{thread_id}`**              | **显式写入一条偏好（不需要线索词）**               |
| GET        | `/openapi-summary`、`/docs`             | 接口速查 / Swagger                     |

> 统计口径：`/`、`/favicon.ico`、`/openapi-summary` 三条不计入「43 个业务接口」；同名路径的 GET 与 DELETE 各算一条。

写接口（导入、连接、激活、删除、口径、问答、Agent）可用 `BI_AUTH_ENABLED=1` + `BI_API_KEY` 开启鉴权。

```bash
# 先测连通性（不会注册）
curl -X POST http://127.0.0.1:8123/datasets/test-connection \
  -H "Content-Type: application/json" \
  -d '{"host":"127.0.0.1","port":3306,"user":"readonly","password":"***","database":"sakila"}'

# 再注册为数据集并切换过去
curl -X POST http://127.0.0.1:8123/datasets/connect \
  -H "Content-Type: application/json" \
  -d '{"name":"DVD 租赁库","host":"127.0.0.1","port":3306,"user":"readonly",
       "password":"***","database":"sakila","notes":"payment.amount 为单笔付款金额"}'
```

```bash
curl -X POST http://127.0.0.1:8123/datasets \
  -H "Content-Type: application/json" \
  -d '{"name":"门店月度","format":"csv","table":"store_metrics",
       "content":"month,store,revenue\n2026-01,北京,12000\n","notes":"revenue 为月度营收"}'
```

---


## 8. 实测结果

| 项目            | 结果                                                                                                                                                                                                                                                                                                                             |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Python 回归测试   | **354 passed + 1 skipped**，含 7 项 `test_live_stack.py`、7 项 `test_embedding_batching.py`、10 项 `test_out_of_scope.py`（本地假 OpenAI 端点，断言 generate / revise / embeddings / ReAct 真的发出 HTTP 请求）、17 项 `test_sql_risk.py`、6 项 `test_observability.py`、7 项 `test_datasource.py`、12 项 `test_value_index.py`、12 项 `test_hybrid_retrieval.py`、2 项 `test_react_result.py` |
| 前端渲染冒烟        | **10/10 视图**通过（Node 内置 DOM 垫片，零第三方依赖）                                                                                                                                                                                                                                                                                          |
| live 链路自检     | `verify_live.py` **5/5 环**通过，本地假端点收到 11 次真实请求（16 条文档按 10+6 分两批写入）                                                                                                                                                                                                                                                              |
| Schema 检索评测   | 10 条标注集，表级 `Recall@15 = 1.0`、`MRR = 1.0`（排第一的是表）                                                                                                                                                                                                                                                                               |
| 端到端评测         | 8 条用例 **8/8**（订单数 12、GMV 5151、客单价 572.33 …）                                                                                                                                                                                                                                                                                    |
| Embedding 对比  | 64/128/256/512 维 + 当前后端，5 组策略的 Recall/MRR 可比                                                                                                                                                                                                                                                                                   |
| Agent 自纠      | 「演示自纠」→ `revise` 回环 1 次 → 第二次 `validate` 通过 → `ok`                                                                                                                                                                                                                                                                             |
| 安全拦截          | `DROP TABLE orders` → `blocked`、`steps` 无 `execute`、不进入 `revise`                                                                                                                                                                                                                                                               |
| 数据导入          | CSV 4 行 → 独立库 → 自动激活 → 通用 SQL 返回 4 行 → 切回内置库                                                                                                                                                                                                                                                                                   |
| 接口 / 静态资源     | 43 个业务接口 + 21 个静态资源全 200                                                                                                                                                                                                                                                                                                       |
| MySQL 直连      | `sakila` 16 张基表 → 注册 → 索引 21 条 → 提问走真实 MySQL 返回 2 行；连接失败返回 400 且不落注册表；列表/详情不含密码                                                                                                                                                                                                                                                |
| 表关系四层来源       | 人工声明 / 建表语句 / 真实外键 / 日志统计 / 命名推断，每条带来源与支持次数；`sakila` 探出 22 条（0.32s）；覆盖率不足时提示 INNER JOIN 会丢几行                                                                                                                                                                                                                                   |
| 聚合口径风险        | 同一库两写法：`SUM(f.rental_rate) JOIN inventory` = **13517.19**（错），`SUM(f.rental_rate) FROM film` = **2980.00**（对），系统判 `high` 并给改写建议；`COUNT` 建议转 `COUNT(DISTINCT ...)`                                                                                                                                                               |
| 异构数据集 live 实测 | 2 个结构无关数据集：语义检索 0.63~0.74 命中各自口径、DeepSeek 生成正确 SQL、越界提问 blocked、泛问题不误伤                                                                                                                                                                                                                                                         |
| Agent 轨迹评测    | 8 条过程用例（工具选择 / 轮次 / 越界）；`offline` 如实返回 `available: false`，不把「没跑」记成 0 分；打分逻辑 10 项单测覆盖                                                                                                                                                                                                                                           |
| 人工确认          | 图级验证：变更请求 → `awaiting_confirmation`（数据集数不变）→ 拒绝不写盘 → 批准恰好新建 1 个数据集；重复恢复不会重复执行                                                                                                                                                                                                                                                  |
| 长期记忆          | 偏好只认「以后 / 默认 / 一律」线索词；6 轮压缩后摘要保留较早 4 行 + 最近 2 轮原文；注入按 `thread_id` 现拼系统提示词                                                                                                                                                                                                                                                      |
| 代码规模          | 约 14600 行（Python 7272、前端 3621、测试 3730）                                                                                                                                                                                                                                                                                         |

一键复现：`python demo.py`（13 步，含导入演示并自动清理，跑完注册表只剩内置库）。

---

## 9. 面试讲法（大模型应用 / Agent 开发岗）

**一句话定位**：基于 MIT 开源项目二次开发的「Schema RAG + LangGraph Agent + Text2SQL」  
数据问答中台，支持**直连 MySQL 或导入自定义数据集**、可切换 embedding 与持久化向量库。

**三段式故事**：

1. **RAG 为什么检索表结构而不是文档**：Text2SQL 的瓶颈是模型不知道有哪些表、字段和  
   「GMV 只算已完成订单」这类口径；索引 22 条（结构 + 字段取值 + 口径），索引大小与数据量无关，  
   也不把业务数据暴露给向量库。
2. **Agent 体现在哪**：默认路径是带 `revise` 回环的 LangGraph 工作流（模型看错误原因重写  
   SQL），另有 `bind_tools` + `ToolNode` 的 ReAct Agent 自主选工具；两条路径共用同一套  
   安全闸门。**主动说明「workflow 不是自主 Agent」**，比硬撑 Multi-Agent 更显判断力。
3. **怎么证明有效**：`/evaluate` 的 Recall@k / MRR、`/evaluate/embeddings` 的策略对比、  
   376 项测试、自纠轨迹与拦截轨迹都能当场翻代码验证；`verify_live.py` 与  
   `tests/test_live_stack.py` 还能证明 DeepSeek / 百炼确实收到了 HTTP 请求，不是规则兜底。

**Agent 工程化的四个抓手**（这部分比「我用了 LangGraph」值钱）：

- **过程可观测**：`/evaluate/agent` 不看答案对不对，看工具选择准确率、平均决策轮次、  
  无效调用率——「该查字段却瞎写」「一个问题翻 8 次表」这类失败只有过程指标能抓到。
- **变更可管控**：写操作在图上的 `gate` 节点 `interrupt()` 暂停，等人批准；  
  **工具本身永远不写**，即使绕过图直接调也改不了状态。
- **上下文可压缩**：偏好存键值对（只认「以后 / 默认」这类线索词），历史压成摘要，  
  记忆按 `thread_id` 每次现拼进系统提示词。
- **工具可区分**：数据 / 文档 / 外部 / 变更四类异质工具，描述里写清使用时机；  
  只给同类工具，考不出「选择」能力，也考不出「选错了怎么纠」。

**最可能被追问的五点**：

- **为什么不用向量数据库？** 22 条文档 44 KB，暴力余弦微秒级，独立服务是过度工程；  
  但补了持久化 `SQLiteVectorStore` 解决「不持久 / 不能增量 / 不能隔离」。要上 Chroma/Milvus  
  只改 `build_schema_store()` 一处，因为依赖的是 LangChain 标准接口。
- **哈希向量和语义 embedding 差在哪？** 哈希只做词面投影，「上月营收」和「上个月卖了多少钱」  
  向量不相似；`BI_EMBEDDING_BACKEND=openai` 切百炼/Ollama 才是真语义向量，评测接口能对比两者。
- **自纠错会不会绕过护栏？** 不会。`recoverable()` 只放行语法错误与空输出，DDL/DML/  
  多语句/注释/越权表直接 `reject`；`retry_count` 设预算防死循环，工具层还再校验一次。
- **ReAct 为什么不默认开？** 它需要真模型；`offline` 是规则生成器，没有 LLM 可自主决策。  
  项目明确返回 `unavailable` 而不是伪造轨迹——**能说清「现在不是什么、为什么、怎么改」  
  比假装有 Agent 更显功力**。
- **导入数据后 offline 为什么回答变通用？** 离线规则模板是零售库专用的；新数据集下会  
  跳过引用不存在表的规则，降级为通用 SELECT。精确分析需 `live` 模式或补规则模板。
- **Text2SQL 最怕什么？** 不是报错，是**不报错但算错**。一对多 JOIN 后对主表金额求和会  
  重复累加（同一批数据 2980 变 13517）；而且膨胀和丢行会互相抵消，**按行数判断必然漏报**。  
  所以先自动探测表关系（22 条 / 0.32s），再用关系图校验每条 SQL 的聚合方向，  
  判 `high` 并给改写建议——这段能讲清"为什么不靠模型自觉、而靠元数据兜底"。

**简历技能栏对齐**：本项目能支撑 `LangChain / LangGraph / RAG / Embedding / VectorStore /
Tool Calling / bind_tools / ToolNode / ReAct / prompt 工程 / 会话记忆 / 长期记忆 / 
HITL 人工确认 / 轨迹评测 / FastAPI / pytest`。  
**不能支撑** `Multi-Agent 协作 / MCP / Runtime(Context/State/Store) / LangSmith /
Tavily`——投这个岗位建议把技能栏收窄到项目真能支撑的词，别被逐词追问翻车。

**HITL 的边界要说准**：做的是「变更类动作暂停 + 批准后执行 + 拒绝不落盘」，  
不是通用的写通道；系统本身只读，唯一的变更是「把查询结果固化成新数据集」。

---

## 10. 如实边界（别被问穿）

- `offline` 是规则模板生成器，**不是真 LLM**；`live` 才真的调用 DeepSeek（SQL 生成 / 自纠 / ReAct）与百炼 `text-embedding-v3`（语义向量），配置与自检见 1.2 节
- 真模型需要**两个不同平台的 Key**：DeepSeek 的给 OPENAI_API_KEY，百炼的给 BI_EMBEDDING_API_KEY；只填一个时另一半会明确降级并标注，不会假装在用
- `HashEmbeddings` 是 feature hashing，**不是语义 embedding**，同义表达泛化弱；  
  `Recall@15=1.0` 是在 10 条小标注集上拿到的，只能证明链路通、指标算对，不代表泛化
- ReAct Agent 需 `BI_MODE=live` + 可用端点；`offline` 明确返回 `unavailable`，不伪造轨迹
- 跨数据集越界拒答依赖模型遵循 `OUT_OF_SCOPE` 指令 + 代码兜底，**不是 100% 硬保证**；  
  换模型后建议重跑该用例。ReAct 路径同样靠模型判断，工具层只保证表白名单
- 导入任意结构 CSV/JSON 都能被索引和检索，但精确自然语言转 SQL 必须 `BI_MODE=live`
- 直连**只实现了 MySQL**（`SQLiteSource` / `MySQLSource` 两个实现）；PostgreSQL / ClickHouse  
  要再写一个 `BaseSource` 子类，接口已抽好，但**不要说自己支持多数据源**，只说"数据源可插拔"
- **MySQL 的只读是"软"的**：SQLite 是文件级 `mode=ro` 物理只读，MySQL 只能靠 1) 只读账号  
  2\) 会话 `READ ONLY` 3) SQL 黑名单。用 root 注册时接口会如实返回 `readonly_account=false`，  
  面试被问"怎么保证不改生产库"要主动说"必须用 `GRANT SELECT` 的只读账号，这不能省"
- 连接密码以明文存在 `data/datasets/manifest.json`（已 gitignore），属本地演示级别；  
  生产应接密钥管理或环境变量引用，当前没做
- 表关系**默认还是探测**出来的：人工声明与建表语句能覆盖，但没上传时仍靠 `*_id` 命名 + 数据验证，改一次列名就可能漏判；  
  同名字段冲突只能提示"含义与粒度可能不同"，**无法自动判定哪张表才是对的**
- 值域索引**列出具体取值的只有低基数短文本列**（≤20 种、每个值 ≤32 字）。超过 20 种的高基数列  
  只写声明（名称类/唯一编码/长文本），能召回表、能决定用 `LIKE` 还是等值，但**取值本身没有进索引**，  
  名称对不对仍靠 SQL 打到库里查 + 为空时回查确认；且值域是**建索引那一刻的快照**，  
  新增了物料名要重建索引（切换数据集会触发）才能被检索到
- 声明是「告诉模型怎么查」，不是「告诉模型有哪些」。真要按 300 种品类名精确落表，  
  得另建别名/同义词表，靠抬高枚举阈值解决不了
- 值域解决的是"这个名称落在哪个字段"，**不解决"字段是什么意思"**。`abc` 这种字段名  
  仍然只能靠你在业务口径里写一句，或者靠 MySQL 的 `COLUMN_COMMENT`
- 聚合风险检测只做**提示**，不改写 SQL、不拦结果。它能识别一对多重复求和、父表行无子记录的丢行、  
  **子表外键为空导致的丢行**、同名字段歧义；更复杂的嵌套子查询、窗口函数目前不解析
- 空外键检测依赖一次真实 `COUNT(*) ... IS NULL`（首次约 3 ms，之后走缓存），所以它反映的是  
  **探测那一刻**的数据状态；批量删改过数据要重启或切数据集才会重算。它也只查「关系数组里已经有的边」，  
  没被探测出来的关系它不会主动去找
- 规则文档已按数据集隔离，但**兜底那份仍是全局的**：没配专属规则的数据集读到的是 `faq.md`，  
  返回里标 `scope=global` 并附一句「未必适用于本数据集」。系统只负责标来源，**不判断「这条规则属于哪个库」**，  
  这件事仍然要人写；不写专属规则就退化成「一套规则打所有库」的老问题
- 外部参考从代码常量挪到了 `data/reference.json`，页面上能改，但**值本身还是演示数据**（`stale=true`、来源写明  
  「内置演示数据」）。接真实汇率/节假日要另写同步任务，当前只是把「改数据」和「改代码」分开了
- 页面上的「规则文档」只覆盖一份 markdown：**没有多文档、没有版本记录、没有生效范围**（改完就是最新，  
  想看「上周那条规则是什么」只能翻 git）。也**没有权限分层**，能打开控制台的人都能改口径 —— 生产环境  
  这里得拆成「谁提、谁批、谁发布」三步，现在一步做完
- 可观测默认**全关**：不配 `LANGSMITH_API_KEY` 也不配 `BI_TRACE_LOG` 就什么都不记。本地通道只有  
  问答级和 SQL 执行级两层，没有节点级细粒度；LangSmith 通道的数据在境外，客户库不能直接开。  
  `trace_id`（审计流水号）与 LangSmith 的 `run_id` 是两套标识，通过返回体的 `trace` 字段关联，不是同一个值
- 内置样例库只有 12 笔订单；导入数据集在 offline 下只能走通用 SQL
- 百炼 `text-embedding-v3` 单次最多 10 条文本，项目已自动分批；把 `BI_EMBEDDING_BATCH_SIZE` 调到 10 以上再连百炼会收到 400
- `SQLiteVectorStore` 是暴力余弦，适合几十~几千条 schema 文档；十万级以上应换 ANN 索引
- 会话用内存 `ConversationStore`，ReAct 用 `MemorySaver`（都在内存），重启丢会话；  
  生产应换 Redis / Postgres checkpointer
- 人工确认只覆盖**一种**变更（把查询结果存成新数据集）。提案本身落盘，但暂停中的**对话状态**  
  在 `MemorySaver` 里，进程重启后无法恢复那个暂停点，只能重新发起
- 轨迹评测的 8 条用例按**内置样例库**标注，换数据集后指标不可比（返回里带 `dataset` 提醒）；  
  它衡量的是「过程合规」，不等于「答案正确」
- 长期记忆的偏好靠**规则抽取**（线索词 + 正则），不是模型抽取；同一键出现冲突值时会覆盖，  
  没有做「哪个更新更可信」的仲裁；摘要只保留最近 12 行，早期内容会被挤出
- 决策轮次上限是经验值（`recursion_limit=30`、用例 `max_steps` 1~3），不是自适应预算
- Web 页面与写接口默认无鉴权（`BI_AUTH_ENABLED=1` 可开启），仅本地演示
- 前端是原生 ES Modules 手写 CSS/SVG，不是 React/Vue 工程化项目

---

## 11. 与上游项目的关系 / 许可

基于 GitHub 上 MIT 许可的 `eiAlex/text-to-sql-chatbot-with-rag`  
（8 个模块 645 行，Copyright (c) 2025 Álex Vieira，见 `LICENSE`）。

**保留的部分**：用 RAG 辅助 Text2SQL 这一核心思路、FastAPI + Web 界面的系统形态、  
只读 SQL 安全与表白名单的思想、查询历史与 CSV 导出、MIT 版权署名。

**重写的部分**：索引对象（数据行 → schema + 业务口径）、向量检索（Chroma + HuggingFace →  
LangChain 标准接口 + 可切换 embedding + 自研持久化 VectorStore）、编排（线性函数 →  
LangGraph 条件边 + 自纠回环 + ReAct Agent）、模型（Gemini → DeepSeek/离线双模式）、  
SQL 校验（sqlglot → 标准库 + `EXPLAIN` 预检 + 强制阻断）、数据导入、评测、测试、  
Web 控制台、配置与文档。业务库换成零售销售样例，与采购 / 合同业务完全无关。  
逐文件文本相似度最高仅约 15%，属重写而非搬运。

### 与已有项目的边界（面试时可说明）

- 与 `procurement_jhj`（采购后端，FastAPI + SQLAlchemy 业务 CRUD）不同：这里没有业务增删改查，  
  是大模型把自然语言转成**只读分析 SQL**，核心是 Schema RAG、Agent 编排与 SQL 安全。
- 与上一版文档 RAG 问答项目不同：那边检索文档片段做问答、有 HITL 人工审核；这边检索  
  **数据库 schema** 生成 SQL，主线是 LangGraph 回环、可切换向量库与数据集导入。

许可：MIT，保留上游版权声明，见 `LICENSE`。
