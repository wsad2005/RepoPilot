# RepoPilot 架构设计（ARCHITECTURE）

> 阶段 0 设计稿 · 2026-12-27

## 1. 总体结构

单进程、本地优先的 Web 应用。FastAPI 提供 REST API 与静态前端，SQLite 保存结构化数据与全文索引，ChromaDB（可选）保存向量。

```
┌──────────────────────────────── Browser (HTML/CSS/JS) ───────────────────────────────┐
│ 项目导入 │ 文件浏览 │ 代码问答 │ Agent 执行轨迹 │ Diff 确认 │ 测试结果 │ 会话历史    │
└──────────────────────────────────────┬─────────────────────────────────────────────┘
                                       │ HTTP (127.0.0.1)
┌──────────────────────────────────────▼─────────────────────────────────────────────┐
│ FastAPI 路由层  api/routes/*   （参数校验、统一错误响应、静态文件挂载）              │
├────────────────────────────────────────────────────────────────────────────────────┤
│ 服务层                               │  Agent 层                               │
│  ProjectService   导入 / 增量索引    │  Runner  状态机、步数与超时控制             │
│  SearchService     FTS5 / 向量 / 混合│  ToolRegistry  注册、JSON Schema 校验      │
│  ChatService       会话、上下文预算   │  tools/*  9 个工具                        │
│  EditService       计划 / Diff / 应用 │  轨迹持久化 → agent_steps                 │
├──────────────────────────────────────┴─────────────────────────────────────────────┤
│ 领域层                                                                             │
│  indexing/   scanner · ignore · python_parser · text_chunker · importer · indexer  │
│  retrieval/  fts · embeddings(provider) · vector_store · fusion · context_builder    │
│  llm/        client · errors                                                        │
│  execution/  runner  （命令白名单、参数列表、超时、输出截断）                         │
│  core/       paths（路径安全）· hashing · text                                      │
├────────────────────────────────────────────────────────────────────────────────────┤
│ 基础设施  db/ (SQLAlchemy)  │  config.py  │  exceptions.py  │  logging_config.py     │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

依赖方向严格自上而下：路由 → 服务 → 领域 → 基础设施。领域层不依赖 FastAPI，便于单元测试。Agent 层通过服务层访问代码库，工具不直接操作数据库。

## 2. 项目目录结构

```
RepoPilot/
├── pyproject.toml            # 元数据、依赖、pytest / ruff 配置
├── .env.example              # 配置占位符（无真实密钥）
├── .gitignore
├── README.md
├── docs/
│   ├── PROJECT_PLAN.md  ARCHITECTURE.md  DATABASE_DESIGN.md  SECURITY_DESIGN.md
├── src/repopilot/
│   ├── __init__.py
│   ├── main.py               # 应用工厂：创建 FastAPI、挂载路由与静态文件
│   ├── config.py             # pydantic-settings：环境变量 + .env
│   ├── exceptions.py         # 统一异常层级
│   ├── logging_config.py
│   ├── core/
│   │   ├── paths.py          # resolve_inside() 等路径安全函数
│   │   └── hashing.py
│   ├── db/
│   │   ├── session.py        # engine / sessionmaker / 事务辅助
│   │   └── models.py         # SQLAlchemy ORM 模型
│   ├── indexing/
│   │   ├── ignore.py         # 目录 / 文件排除规则
│   │   ├── scanner.py        # 遍历、过滤、编码、哈希
│   │   ├── python_parser.py  # ast → CodeChunk 列表
│   │   ├── text_chunker.py
│   │   ├── import_resolver.py
│   │   ├── parser.py         # 按后缀分派解析器的入口
│   │   └── indexer.py        # 全量 / 增量索引编排
│   ├── retrieval/
│   │   ├── fts.py            # FTS5 查询构建与 BM25 排序
│   │   ├── embeddings.py     # EmbeddingProvider 协议 + OpenAI 兼容实现
│   │   ├── vector_store.py   # ChromaDB 封装
│   │   ├── fusion.py         # RRF 融合 + 去重
│   │   └── context_builder.py
│   ├── llm/
│   │   ├── client.py         # OpenAI 兼容 chat / embeddings 调用
│   │   └── errors.py
│   ├── agent/
│   │   ├── states.py         # AgentState 枚举
│   │   ├── registry.py       # ToolRegistry
│   │   ├── runner.py         # Agent 循环
│   │   ├── context.py        # ToolContext
│   │   └── tools/            # list_files / search_code / read_file / get_symbol /
│   │                         # search_references / get_project_structure /
│   │                         # run_pytest / run_ruff / get_git_diff
│   ├── execution/runner.py   # 白名单命令执行
│   ├── edit/
│   │   ├── planner.py  diff_builder.py  applier.py  git_state.py
│   ├── services/             # project / search / chat / agent / edit
│   ├── evaluation/           # 评测题集（questions）、Agent 评测（agent_eval）、示例仓库（sample_repo）
│   └── api/
│       ├── deps.py  errors.py
│       └── routes/           # projects / files / search / chat / agent / changes / config
├── web/                      # 前端静态文件：index.html、css/、js/
├── tests/
│   ├── conftest.py  unit/  integration/  evaluation/
├── scripts/                  # make_demo_repo / eval_retrieval / eval_agent_tools / accept_stage*_server
└── data/                     # 运行时数据（gitignore）：数据库、向量库、备份
```

## 3. 运行环境约定（Windows 11）

- 解释器：`py -3.14`（3.14.3），**不要使用 PowerShell 中的 `python`**，它指向 MinGW 版解释器。
- 虚拟环境：`.venv\`，所有命令通过 `.venv\Scripts\python.exe -m ...` 执行。
- 路径：代码内部统一使用 `pathlib.Path`，不在源码中硬编码分隔符。
- SQLite：数据库文件位于 `data/repopilot.db`，Windows 下文件被进程占用时无法删除，测试一律使用临时目录。
- ChromaDB：`data/chroma/`。

## 4. 关键设计决策

### 4.1 代码块 = 符号（单表设计）

Python 的每个类、函数、方法既是“代码块”也是“符号”。如果把代码块表和符号表分开，同一份代码要存两遍，且 `get_symbol` 需要两表联查。
**决策：只设一张 `code_chunks` 表**，符号属性（名称、全限定名、签名、文档字符串）作为该表的列；非 Python 文件的文本块这些列为空。详见 DATABASE_DESIGN.md。

### 4.2 模块头部代码块

模块级代码（导入、常量、全局配置）不属于任何函数，但对理解“这个文件依赖什么”很重要。
**决策：**生成一个 `kind=module` 的代码块，覆盖文件开头到第一个类 / 函数定义之前的连续行。

### 4.3 语法错误降级，不中断

`ast.parse` 失败的文件不能让整个项目索引失败。
**决策：**捕获 `SyntaxError`，记录 warning 日志，该文件降级为文本切块，并在 `files` 表标记 `parse_status='fallback'`。可查询哪些文件解析失败。

### 4.4 全文检索先于向量检索

FTS5 零依赖、可离线、启动快，能覆盖“用户登录接口在哪里”这类标识符查询。
**决策：**FTS5 是始终启用的基线；向量检索是可选增强。只有同时满足“配置了 Embedding 密钥”且“检索模式设为 hybrid”时才启用混合检索。

### 4.5 混合检索用 RRF 融合，不调权重

BM25 分数与向量距离的量纲不同，直接加权需要调参且不稳定。倒数排名融合（RRF）只依赖排名，公式简单：
`score(d) = Σ 1 / (k + rank_i(d))`，k 取 60（文献常用值）。无需训练、可解释。

### 4.6 LLM 调用直接用 httpx，不用 SDK

OpenAI 兼容接口本质上就是两个 HTTP 端点。自己封装的好处：错误分类完全可控（鉴权 / 限流 / 超时 / 上下文超长 / 服务端错误），测试用 respx Mock 即可，不产生费用。

### 4.7 单 Agent 循环 + 显式状态，不引入框架

需求本质是一个“模型 ↔ 工具”循环。用 LangGraph 会引入额外概念和依赖，对当前复杂度没有收益。自定义约 150 行的循环逻辑 + 轨迹表即可满足可观察性要求。若后续出现需要人工中断恢复的长流程，再评估引入。

### 4.8 同步 SQLAlchemy，不用异步

索引与检索都是本地 SQLite 操作，耗时在毫秒到秒级。异步会带来 session 生命周期管理的复杂度，收益很小。LLM 调用阶段是 IO 密集，但 Agent 任务采用“提交任务 → 轮询轨迹”模式，不需要 SSE 长连接。

## 5. 索引流程

```
用户导入 root_path
  → paths.resolve_inside() 校验根目录
  → Scanner.walk()
      · 跳过忽略目录（.git .venv venv node_modules __pycache__ dist build ...）
      · 跳过敏感文件（.env* *.pem *.key id_rsa* credentials* secrets*）
      · 跳过二进制（后缀黑名单 + 内容含 \0）
      · 限制：单文件 ≤ 1 MB，单项目 ≤ 20000 文件
      · 编码：utf-8-sig → gb18030 → 跳过并记录
      · 计算 sha256
  → 与 files 表对比，分三类
      新增   → 解析并写入
      哈希变化 → 删除旧代码块（含向量）→ 重新解析写入
      已消失 → 删除文件记录及其代码块（含向量）
      未变化  → 跳过
  → 单事务提交，返回统计 {added, updated, removed, unchanged, failed}
```

增量索引的判定依据是**文件内容哈希**，与 mtime 无关，避免 git checkout 导致的全量重建。

## 6. 检索流程

```
query
  ├─ 关键词：提取标识符 / 数字 / 中文词 → 双引号短语转义 → OR 连接
  │          → FTS5 MATCH → ORDER BY bm25(code_chunks_fts, 8.0, 4.0, 2.0, 1.0)
  └─ 向量（仅 hybrid）：EmbeddingProvider → ChromaDB（余弦距离，按 project_id 过滤，
        │                  丢弃距离 > EMBEDDING_MAX_DISTANCE 的结果）
        ↓
     RRF 融合（k = 60，只看排名）→ 按代码块 id 去重
        ↓
  ContextBuilder：按字符预算裁剪（CONTEXT_MAX_CHARS），相邻片段合并，附 [C1] 路径:起止行 (符号名)
        ↓
  LLM 生成回答，引用标签 [Cn] 被替换为 [路径:起止行]
        ↓
  返回 {retrieval_mode, warnings, results / answer, citations}
```

要点：

- **BM25 列加权**：符号名 8.0、文档字符串 4.0、限定名 2.0、代码正文 1.0，按名字找符号时定义排在引用之前。
- **查询转义**：用户输入先拆成带引号的短语再拼接，`AND`、`OR`、`NOT`、`*`、引号等不会被当作 FTS5 语法执行；每项同时匹配原词与前缀（`"token" OR "token"*`），缓解驼峰命名不被分词的问题。英文停用词（`how`、`the`、`does` 等）被丢弃。
- **距离上限**：向量检索总会返回“最近”的若干结果，哪怕毫不相关。`EMBEDDING_MAX_DISTANCE`（默认 0.75，未用真实模型校准）把过远的结果判为不相关，使“代码库里没有答案”的问题得到空证据，而不是拼凑出伪证据。
- **向量索引同步**：导入 / 重索引在数据库事务提交后，按 `chunk_id + content_hash` 与向量库对账，只对缺失或变化的代码块调用 Embedding，无改动时不产生任何请求。
- **集合重建**：更换 `EMBEDDING_MODEL` 或距离度量时自动清空并重建向量集合；同名模型输出维度变化时给出明确提示，不会写入损坏的向量。
- **引用**：提示词要求模型用 `[Cn]` 标注依据，服务端只把确实提供过的标签替换成 `[路径:起止行]`；出现未提供的标签时追加 `unknown_citation` 警告。引用中的路径与行号来自索引，不是模型生成的。
- **检索模式如实报告**：`retrieval_mode` 是实际执行的模式。降级时附带 `warnings`：`embedding_not_configured`（未配置 Embedding）、`vector_search_failed`（向量检索出错，本次仅关键词）、`vector_index_stale`（向量索引落后于代码，需重新索引）。关键词检索不会以语义检索的名义展示。

`retrieval_mode` 字段取值 `keyword` 或 `hybrid`，每个检索与问答响应都携带，前端始终显示。

## 7. API 设计

统一前缀 `/api`，JSON 传输。错误响应格式：`{"error": {"code": "...", "message": "...", "details": {...}}}`。

### 阶段 1

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查，含数据库版本 |
| POST | `/api/projects` | 导入仓库 `{root_path, name?, trust_code_execution?}`，导入即索引 |
| GET | `/api/projects` | 项目列表 |
| GET | `/api/projects/{id}` | 项目详情 |
| DELETE | `/api/projects/{id}` | 删除项目及其索引 |
| POST | `/api/projects/{id}/reindex` | 增量重建索引，返回统计 |
| GET | `/api/projects/{id}/files?prefix=&suffix=` | 文件列表 |
| GET | `/api/projects/{id}/files/tree` | 目录树 |
| GET | `/api/projects/{id}/files/content?path=` | 文件内容（路径校验） |
| GET | `/api/projects/{id}/chunks?file=&kind=` | 代码块列表 |
| GET | `/api/projects/{id}/chunks/{chunk_id}` | 单个代码块 |
| GET | `/api/projects/{id}/symbols?q=&kind=` | 符号查询 |
| GET | `/api/projects/{id}/symbols/{qualified_name}` | 按全限定名取定义 |
| GET | `/api/projects/{id}/imports?file=` | 导入关系（指定文件或全项目） |
| POST | `/api/projects/{id}/trust` | 由用户开启 / 关闭“允许运行 pytest 与 ruff” |
| GET | `/api/config` | 当前生效配置（密钥脱敏）与 `retrieval_mode` |

读取文件内容的接口在文件自上次索引后被修改时返回 `stale: true`，前端据此提示重新索引。

### 阶段 2

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/projects/{id}/search` | 检索 `{query, top_k?, mode?}`；返回 `retrieval_mode`、`tokens`（实际使用的关键词）、`warnings`、`results`（含 `rel_path`、`start_line`、`end_line`、`name`、`score`、`sources`（`keyword` / `vector`）、`distance`） |
| GET / POST | `/api/projects/{id}/conversations` | 会话列表（按最近活动排序，含 `message_count`）/ 新建 |
| GET / DELETE | `/api/conversations/{id}` | 会话详情 / 删除会话 |
| GET | `/api/conversations/{id}/messages` | 历史消息（含每条回答的引用与检索模式） |
| POST | `/api/conversations/{id}/messages` | 提问 `{content}`；返回 `answer`、`citations`、`retrieval_mode`、`warnings`、`context_chunks`、token 用量 |

阶段 2 对阶段 1 接口的扩展：`POST /api/projects` 与 `POST /api/projects/{id}/reindex` 的响应增加 `vector_sync`（`{embedded, removed, unchanged, error}`）；未配置 Embedding 时为 `null`。未配置大模型时提问返回 `llm_not_configured` 错误，并列出缺少的配置项。

### 阶段 3

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/projects/{id}/agent/runs` | 提交任务 `{task}`，返回 `run_id` |
| GET | `/api/agent/runs/{run_id}` | 运行状态与最终结论 |
| GET | `/api/agent/runs/{run_id}/steps?after=` | 增量拉取执行步骤 |
| POST | `/api/agent/runs/{run_id}/cancel` | 取消 |

### 阶段 4

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/projects/{id}/changesets` | 创建变更集 `{title?, plan, changes: [{path, edits: [{old_text, new_text}] 或 new_content}], run_id?}` |
| GET | `/api/projects/{id}/changesets` | 项目的变更集列表 |
| GET | `/api/changesets/{id}` | 变更集：修改计划、逐文件 Diff、before / after、`confirm_token`、状态 |
| POST | `/api/changesets/{id}/apply` | `{confirm_token, confirm_dirty_worktree?}` 应用修改 |
| POST | `/api/changesets/{id}/reject` | 拒绝 |
| POST | `/api/changesets/{id}/rollback` | 从备份恢复 |
| GET | `/api/projects/{id}/git/status` | 工作区是否干净 |

前端静态文件挂载在 `/`（`web/` 目录），API 路由先注册，静态目录只提供文件，不做接口转发。

## 8. Agent 工作流

### 8.1 状态

```
PENDING → PLANNING → REASONING ⇄ TOOL_EXECUTING → FINALIZING → DONE
                        │              │
                        └──────────────┴→ FAILED | TIMEOUT | CANCELLED | MAX_STEPS
```

| 状态 | 含义 |
|---|---|
| PENDING | 任务已创建，尚未开始 |
| PLANNING | 首次调用模型，模型决定第一步 |
| REASONING | 等待模型响应 |
| TOOL_EXECUTING | 执行模型请求的工具 |
| FINALIZING | 模型返回最终回答（无工具调用） |
| FAILED / TIMEOUT / CANCELLED / MAX_STEPS | 终止状态 |

### 8.2 主循环（伪代码）

```python
def run(task, deadline, max_steps):
    messages = build_system_and_task(task)
    while True:
        if cancelled:
            return CANCELLED
        if now > deadline:
            return TIMEOUT
        if steps >= max_steps:
            return MAX_STEPS
        transition(REASONING)
        resp = llm.chat(messages, tools=registry.openai_tools())
        messages.append(resp.message)
        if not resp.tool_calls:
            record_step(final_answer=resp.content)
            return DONE
        for call in resp.tool_calls:  # 校验失败 → 作为错误结果回传，不抛出
            transition(TOOL_EXECUTING)
            try:
                args = registry.validate(call.name, call.arguments)
                result = registry.execute(call.name, args, ctx)
            except ToolError as e:
                result = {"error": str(e)}
            result = truncate(result)
            record_step(call, result)
            messages.append(tool_message(call.id, result))
```

### 8.3 工具清单

| 工具 | 参数 | 底层 | 安全约束 |
|---|---|---|---|
| `list_files` | `prefix?, suffix?, limit?` | files 表 | 结果数上限 |
| `search_code` | `query, top_k?` | SearchService | FTS5 关键词转义 |
| `read_file` | `path, start_line?, end_line?` | 文件系统 | 路径必须在仓库内**且已索引**；行数与字节上限 |
| `get_symbol` | `qualified_name` | code_chunks | — |
| `search_references` | `symbol, file?` | FTS5 + import_edges | — |
| `get_project_structure` | `max_depth?` | files 表 | — |
| `run_pytest` | `paths?, args?` | execution/runner | 仅受信任项目；参数白名单 |
| `run_ruff` | `paths?, args?` | execution/runner | 同上 |
| `get_git_diff` | `path?` | `git diff`（固定参数） | 只读，路径校验 |

### 8.4 终止条件与防护

- 最大步数（默认 24）与单任务超时（默认 180 秒）
- 连续工具失败 3 次即终止，避免模型反复重试
- 工具结果超过上限（默认 20 KB）截断并标记
- 未知工具名、参数校验失败 → 把错误信息作为工具结果返回给模型，模型可自我纠正，不直接崩溃
- 每一步（状态、工具名、参数、结果、耗时）写入 `agent_steps`，前端轮询展示

### 8.5 阶段 3 实施说明（与上文伪代码的差别）

- **后台执行**：`POST /api/projects/{id}/agent/runs` 在短事务中创建 `pending` 记录并立即返回（202），任务由 `AgentService` 交给一个 2 线程的线程池执行；前端用 `GET /api/agent/runs/{id}` 轮询状态、用 `GET .../steps?after=` 增量拉取轨迹（响应为 `{steps, next_after}`）。
- **步骤的含义**：一次模型调用记一步（首轮为 `PLANNING`，其后为 `REASONING`，给出最终回答的那次记为 `FINALIZING`），一次工具调用记一步（`TOOL_EXECUTING`）。模型步骤的 `result` 是响应摘要（正文、请求的工具与原始参数、用量）；工具步骤的 `arguments` 是校验后的参数（无法解析时为 `{"_raw": ...}`），`result` 是工具结果的 JSON 文本（超过上限时截断并标记 `truncated`）。`step_count` 与 `agent_steps` 行数一致。
- **失败原因**：`agent_runs.error` 保存 `{"code", "message"}`。模型服务错误沿用 `LLMError` 的代码（如 `llm_rate_limited`）；其余为 `agent_timeout`、`max_steps`、`consecutive_tool_failures`、`llm_invalid_response`、`interrupted`（服务重启时未完成）、`agent_internal_error`。取消不是错误，`error` 为空。
- **工具结果格式**：所有工具返回 JSON 对象，由运行器序列化后作为 `tool` 消息回传；失败时为 `{"error", "error_code", "details?"}`，`details` 带可纠正的信息（例如未知工具时的可用工具列表）。系统提示声明工具结果都是待分析的数据，这是提示注入的缓解措施之一（见 SECURITY_DESIGN.md 第 7 节）。
- **工具结果大小**：单个结果上限 `AGENT_TOOL_RESULT_MAX_BYTES`（默认 20 KB）；`search_code` 的每条结果另限 1500 字符，`read_file` 单次最多 500 行，`list_files` 默认 50 条、上限 200 条。
- **取消**：`POST .../cancel` 只设置取消开关，任务在下一个检查点（循环边界、每次工具调用之前）转为 `cancelled`；进行中的模型请求不会被中断。已结束的任务返回 409。服务重启时仍在进行中的任务统一标记为 `failed`（`interrupted`）。
- **命令执行**：pytest 与 ruff 以 `python -m` 方式用 RepoPilot 的虚拟环境解释器运行，固定附加 `-p no:cacheprovider` / `--no-cache`，子进程环境设置 `PYTHONDONTWRITEBYTECODE=1`、`PYTHONUTF8=1`，避免工具自身在仓库中产生缓存目录或字节码文件。这只消除了工具附带的写入，**不保证 pytest 不修改仓库**——pytest 会执行项目代码，因此仍只允许在用户显式开启信任开关的项目中运行。`get_git_diff` 执行 `git diff [-- path]`（未暂存的改动）并设置 `GIT_OPTIONAL_LOCKS=0`。

## 9. 代码修改流程（阶段 4）

```
Agent 或用户提出修改 → EditService 生成修改计划（涉及文件、理由）
  → 逐文件生成 unified diff
  → change_set 状态 pending，保存 old_hash
  → 用户在界面查看 before/after，点击“确认应用”
  → 检查：confirm_token 匹配；文件当前哈希 == old_hash；路径在仓库内
  → 备份原文件到 data/backups/<changeset_id>/ → 原子写入
  → 状态 applied；失败则从备份恢复并标记 failed
```

### 9.1 阶段 4 实施说明（与上图的差别）

- **变更集的来源**：目前只有用户手动创建（页面“手动提出修改”表单 → `POST /api/projects/{id}/changesets`）。`change_sets.run_id` 可以记录来源任务，但 Agent 任务本身不会产生变更集，方案待定（见 PROJECT_PLAN.md 第 6 节）。
- **修改的描述方式**：每个文件要么给出 `edits`（`old_text` 必须在文件中恰好出现一次，替换为 `new_text`），要么给出整文件的 `new_content`。匹配时先把文件内容和 `old_text` 的换行统一为 LF 再比较，写回时恢复文件原有的换行风格（LF / CRLF）和 BOM，避免把整个文件的换行符改掉。
- **确认的含义**：`confirm_token` 在创建变更集时随机生成，详情接口把它和 Diff 一起返回；apply 必须原样带回这个值，服务端用常量时间比较。页面的“确认应用”是两步按钮（首次点击只把按钮变为“再次点击确认”，5 秒内再点击才发送请求），不使用浏览器原生对话框。任何修改内容的变化都会生成新的变更集和新的令牌，所以确认总是对应页面当时展示的那一版 Diff。
- **过期检测**：apply 开始时先对所有文件比对当前哈希与 `old_hash`，只要有一个文件不同（包括文件被删除或无法读取），整批拒绝、不写任何文件，返回 409 `stale_changeset` 并列出变化的文件，用户需要重新生成变更集。
- **Git 工作区**：项目在 Git 仓库中且 `git status --porcelain` 非空时，apply 需要 `confirm_dirty_worktree=true`，否则返回 409 `dirty_worktree`；非 Git 仓库不做这项检查。
- **逐文件结果**：apply 与 rollback 的响应都带 `files: [{path, status, error?}]`，状态含义见 `repopilot/edit/applier.py`。应用失败时状态为 `failed`，其中已写入的文件会尝试从备份恢复，恢复是否成功逐文件记录；备份阶段失败时状态保持 `pending`，可重试。
- **并发**：同一变更集的应用、恢复、拒绝在 `EditService` 内按变更集 id 串行执行（进程内锁）；状态在锁内重新读取，并在释放锁之前提交到数据库，后到的请求因此能看到先到请求的结果（已被应用 → 409）。这把锁只在一个进程内有效，RepoPilot 必须以单进程方式运行。
- **恢复的语义**：只恢复“当前内容仍等于应用后内容”的文件；应用后又被修改的文件跳过（`skipped_modified`），变更集保持 `applied` 并记录 `rollback_partial`；备份丢失等情况导致恢复失败时返回 500 `rollback_failed`，可重试。
- **前端**：`web/` 下是原生 HTML / CSS / JS（无构建步骤），hash 路由 `#/projects`、`#/projects/{id}/files|chat|agent|changes`（可带 `?run=`、`?c=`、`?id=`）。所有动态内容通过 `textContent` 写入；任务轨迹按 `after` 增量轮询直到任务进入终止状态；应用、恢复、删除后重新从服务端加载列表与详情，页面状态以服务端为准。

## 10. 测试策略

| 层级 | 范围 | 方式 |
|---|---|---|
| 单元 | 路径安全、扫描、AST、切块、导入解析、FTS5 查询构建、RRF、工具校验 | 纯函数 + `tmp_path` |
| 集成 | 索引器、检索服务、API、Agent 循环 | 临时 SQLite 文件 + `fastapi.testclient` |
| Mock | LLM / Embedding | respx 拦截 httpx 请求；Agent 测试注入脚本化假模型 |
| 命令执行 | 超时、非法参数 | 受控子进程 |
| 评测 | 检索命中率、工具选择 | 题集在 `repopilot/evaluation/`；`scripts/eval_retrieval.py` 与 `scripts/eval_agent_tools.py` 可对真实模型运行，自动化测试用假模型验证评测机制 |
| E2E | 浏览器全流程 | 阶段 4 用真实服务 + 假模型手工走通（见 PROJECT_PLAN.md 5.3）；自动化 E2E 未做 |
