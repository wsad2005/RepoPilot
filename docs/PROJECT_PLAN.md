# RepoPilot 项目计划（PROJECT_PLAN）

> 版本：v0.1 · 阶段 0 · 2026-12-27
> 状态：设计稿，等待阶段 0 验收

## 1. 项目定位

**RepoPilot —— AI 代码库理解与研发任务助手。**

用户导入一个本地 Git 仓库，系统对其建立**结构化代码索引**（不是简单文本切块），然后基于代码证据回答技术问题、定位 Bug、拆解研发任务，并在**用户确认后**辅助修改代码和运行测试。

一句话卖点：**基于 AST 的结构化代码索引 + 可观察的单 Agent 工具调用 + 带确认机制的安全代码修改。**

### 1.1 与已有项目的差异（避免重复）

| 已有项目 | 已覆盖能力 | RepoPilot 的增量 |
|---|---|---|
| rag-knowledge-base | 通用文档 RAG | 面向**代码**：AST 结构切块、符号级检索、行号引用 |
| ai-agent-workflow | 基础 Agent / Function Calling / ToolRegistry | 生产级：状态机、超时与步数上限、执行轨迹持久化、工具安全边界 |
| llm-api-assistant | 大模型 API 封装 | 多轮会话、上下文预算控制、基于证据的问答约束 |

RepoPilot 复用这些项目沉淀的**经验**，但代码全部重写，不复制旧代码。

### 1.2 范围边界

**v1.0 要做的**

- 本地仓库导入、扫描、忽略规则、增量索引
- Python AST 结构解析（模块 / 类 / 函数 / 方法 / 参数 / 文档字符串 / 导入关系）
- 非 Python 文件的文本切块
- SQLite FTS5 + BM25 全文检索；可选 ChromaDB 向量检索与混合检索
- 基于代码证据的问答，带文件路径与行号引用
- 单 Agent 状态机 + 9 个工具 + 执行轨迹
- Diff 生成 → 用户确认 → 应用 / 恢复
- 白名单限制的 pytest / Ruff 执行
- 原生 HTML/CSS/JS 前端
- 单元 / 集成 / 端到端 / 检索质量 / 工具调用评测，GitHub Actions

**v1.0 明确不做（避免过度设计）**

- 多 Agent 协作、LangGraph / LangChain
- JavaScript / TypeScript 的 AST 解析（v1 仅文本切块，后续用 tree-sitter 评估）
- 后台任务队列（Celery / Redis）、Docker 编排
- 流式输出 SSE（v1 用轮询获取 Agent 轨迹）
- 用户登录与多租户（工具默认只监听 127.0.0.1）
- Git 远程操作（push / pull / commit）——RepoPilot 不做任何远程 Git 操作

## 2. 开发环境检查结果（2026-12-27 实测）

| 项目 | 结果 | 结论 |
|---|---|---|
| 工作区 `C:\Users\qiaojiahe\Music\1227` | 空目录，无已有文件 | 无需保护现有内容 |
| 标准 Python（`py` 启动器默认） | **3.14.3** `C:\Users\qiaojiahe\AppData\Local\Python\pythoncore-3.14-64\` | 项目使用此解释器 |
| PowerShell 中 `python` 命令 | 指向 **MSYS2/MinGW 版** `D:\msys64\mingw64\bin\python.exe` | ⚠️ 不能用于本项目 |
| 系统 Python 3.13 | 未安装（仅有 WorkBuddy 内置 3.13，不应依赖） | 统一使用 3.14 |
| pip | 26.0.1 | 可用 |
| uv | 未安装 | 不依赖，使用 `py -m venv` + pip |
| Git | 2.55.0.windows.3 | 可用 |
| Node.js | 22.23.4 | 前端不需要 Node，仅作参考 |
| Ruff（全局） | 未安装 | 作为项目依赖安装 |
| 已安装的相关包 | 仅 numpy | 全新环境，无冲突 |
| SQLite / FTS5 | 3.53.1，FTS5 可用，`bm25()` 正常 | 检索方案可行 |
| Chromium 等浏览器 | 未检查 | 阶段 4 验收时确认 |

### 2.1 关键环境风险与处理

**风险 1：`python` 命令指向 MinGW 版解释器。**
MinGW 构建的 Python 缺少大量预编译 wheel，ChromaDB 的依赖链很可能无法安装。
**处理：项目所有命令一律使用虚拟环境内的绝对解释器 `.venv\Scripts\python.exe`，或 `py -3.14`，从不直接敲 `python`。** 详见 ARCHITECTURE.md 第 2 节。

**风险 2：Python 3.14 较新，ChromaDB 兼容性未知。**
已做真实冒烟测试（临时虚拟环境，安装后运行，测完清理）：

| 验证项 | 结果 |
|---|---|
| `pip install` 全部依赖（含 chromadb、fastapi、sqlalchemy、httpx、pytest、ruff、jsonschema、uvicorn） | 成功，均有 cp314 wheel |
| 导入全部依赖 | 成功 |
| FTS5 全文检索 + `bm25()` 排序 | 正确 |
| AST 提取类 / 方法起止行号与参数 | 正确（`end_lineno` 可用） |
| ChromaDB `PersistentClient` 增 / 查 / 删 | 正确 |
| `subprocess` 以参数列表调用 Ruff / pytest（无 shell） | 正常返回版本号 |

版本：fastapi 0.168.5 · pydantic 2.14.4 · sqlalchemy 2.1.10 · httpx 0.29.0 · chromadb 1.5.9 · pytest 9.2.0 · ruff 0.17.8。
**结论：技术栈在 Python 3.14 上可行。** 阶段 1 第一步会在项目自己的虚拟环境中再验证一次，并把版本固定到 `pyproject.toml`。

**风险 3：ChromaDB 依赖较重**（含 numpy、grpc、onnxruntime 等）。它仅在需要向量检索时导入；纯关键词模式下不加载，保证“不配 API Key 也能用”。

## 3. 技术栈（最终选型）

| 层 | 选型 | 理由 |
|---|---|---|
| Web 框架 | FastAPI + Uvicorn | 已熟悉；自带 OpenAPI 文档便于调试 |
| 数据校验 | Pydantic v2 + pydantic-settings | 请求模型与配置管理 |
| 数据库 | SQLite + SQLAlchemy 2.x（同步） | 单机工具，无需异步与独立数据库服务 |
| 全文检索 | SQLite FTS5（内置 bm25） | 零额外依赖，满足第一阶段 |
| 向量检索 | ChromaDB（本地持久化） | 已熟悉；嵌入式部署 |
| Embedding / LLM | httpx 直连 OpenAI 兼容接口 | 不引入 SDK，接口透明、便于 Mock 与错误分类 |
| 参数校验 | jsonschema（JSON Schema 校验工具参数） | 已是 chromadb 依赖，显式声明 |
| 代码解析 | 标准库 `ast` | Python 项目首选，无需第三方解析器 |
| 测试 | pytest + respx（Mock httpx）/ monkeypatch | 真实 API 一律 Mock，不产生付费调用 |
| 代码质量 | Ruff（lint + format） | 快，统一风格 |
| CI | GitHub Actions（windows-latest + ubuntu） | 验证 Windows 可运行性 |
| 前端 | 原生 HTML / CSS / JavaScript | 无构建步骤，符合首版要求 |

未引入：LangGraph、LangChain、Celery、Redis、Docker、前端框架、openai SDK。

## 4. 分阶段实施计划

每个阶段独立开发、运行、测试、验收，**验收通过后才进入下一阶段**。

### 阶段 0：架构设计（当前）

产出：本文档、ARCHITECTURE.md、DATABASE_DESIGN.md、SECURITY_DESIGN.md。
验收：设计自审完成，无过度设计与已知安全漏洞，阶段 1 任务清单确认。

### 阶段 1：项目基础与代码仓库解析

目标：能导入真实 Python 项目，扫描文件，解析函数和类，查询代码块。

1. 初始化：虚拟环境、`pyproject.toml`、依赖固定、Ruff 配置、`.gitignore`、`.env.example`、`git init`
2. 配置模块、统一异常体系、日志配置
3. SQLite + SQLAlchemy：连接、建表、迁移版本号
4. 路径安全模块（核心，先行测试）
5. 仓库扫描器：忽略规则、二进制与敏感文件过滤、大小与数量限制、编码处理、哈希
6. Python AST 解析器 → 结构化代码块；语法失败降级为文本切块
7. 文本切块器（非 Python 文件）
8. 导入关系提取与项目内解析
9. 索引器：全量 + 增量（新增 / 修改 / 删除）
10. FTS5 同步维护（触发器）
11. REST API：项目增删查、索引、文件、代码块、符号、导入关系
12. pytest：解析 / 路径安全 / AST / 切块 / 增量索引 / API
13. 用一个真实 Python 仓库做手工验收

验收标准：导入真实项目后，`GET /api/projects/{id}/symbols` 能列出函数和类，`GET /api/projects/{id}/chunks/{id}` 返回正确的起止行与代码；修改一个文件后重新索引，只重新解析被改动的文件；删除文件后其代码块同步消失。

### 阶段 2：代码检索与 RAG

FTS5 检索服务、Embedding Provider 接口、ChromaDB 向量库、RRF 混合检索、上下文组装、LLM 客户端（超时 / 错误分类 / 重试）、引用提取、多轮会话、检索模式显式展示。
验收：提问后返回带文件路径和行号的回答；不配 Key 时明确显示“关键词检索”；评测集上检索命中率达标。

**状态：已完成，待验收**（2026-12-27）。实施结果见 5.1。

### 阶段 3：Agent 与研发工具

Agent 状态机、ToolRegistry、9 个工具、参数校验、轨迹持久化、终止条件、Bug 分析流程、命令执行器。
验收：对真实仓库提研发任务，Agent 自主选择工具完成分析，轨迹可逐步查看，异常情况（未知工具 / 错误参数 / 超时）可控。

**状态：已实现，待验收**（2026-12-27）。实施结果见 5.2。

### 阶段 4：Diff、安全和产品界面

修改计划 → Diff → 确认 → 应用 → 恢复；Web 前端全部页面；会话历史；轨迹与测试结果展示。
验收：浏览器内完成导入 → 问答 → 任务分析 → 查看 Diff → 确认 → 运行测试全流程。

**状态：已实现，用户已同意进入阶段 5**（2026-12-27）。实施结果与未实现项见 5.3：页面中的“运行测试”入口与 Agent 自动产生变更集尚未实现，方案待定。

### 阶段 5：测试、评测和 GitHub 发布

补充集成 / E2E / 错误场景测试；检索质量评测；Agent 工具调用评测；GitHub Actions；README；架构图；演示截图；Windows 安装说明；演示数据。
验收：CI 全绿，README 无未实现功能描述。**推送由你本人执行。**

**状态：已实现，等待验收**（2026-12-27）。实施结果见 5.4。仓库已推送到 GitHub（公开仓库 https://github.com/wsad2005/RepoPilot），推送后的首次 CI 运行全部通过。

## 5. 阶段 1 具体实施任务清单

按顺序执行，每完成一组运行一次测试。

| # | 任务 | 产出 | 验证方式 |
|---|---|---|---|
| 1.1 | 初始化项目骨架 | `pyproject.toml`、`.gitignore`、`.env.example`、`src/repopilot/` 空包、`tests/`、`.venv`、Ruff 配置 | 安装成功，`pytest` 与 `ruff check` 可运行 |
| 1.2 | 配置 + 异常 + 日志 | `config.py`、`exceptions.py`、`logging_config.py` | 单元测试 |
| 1.3 | 数据库基础 | `db/session.py`、`db/models.py`、FTS5 建表 | 单元测试：建表、CRUD |
| 1.4 | **路径安全** | `core/paths.py` | 恶意路径测试：`..`、绝对路径、符号链接、大小写、UNC |
| 1.5 | 仓库扫描器 | `indexing/scanner.py`、`indexing/ignore.py` | 单元测试：忽略目录、敏感文件、二进制、大小限制、编码 |
| 1.6 | Python AST 解析器 | `indexing/python_parser.py` | 测试：模块 / 类 / 函数 / 方法 / 嵌套 / 异步 / 装饰器 / 语法错误降级 |
| 1.7 | 文本切块器 | `indexing/text_chunker.py` | 测试：按行切块、不重叠、边界正确 |
| 1.8 | 导入关系提取 | `indexing/import_resolver.py` | 测试：绝对 / 相对导入解析、无法解析时记录 |
| 1.9 | 索引器（全量 + 增量） | `indexing/indexer.py` | 测试：新增 / 修改 / 删除三种场景，FTS5 同步 |
| 1.10 | REST API | `api/` 路由 + 服务层 | `TestClient` 集成测试 |
| 1.11 | 真实仓库验收 | 导入一个真实 Python 项目 | 手工 + 脚本化验收 |
| 1.12 | 阶段汇报 | 测试结果、变更清单、遗留问题 | 你确认后进入阶段 2 |

预计新增文件约 25 个，测试文件约 8 个。

## 5.1 阶段 2 实施结果（2026-12-27）

| 模块 | 位置 | 要点 |
|---|---|---|
| 关键词检索 | `retrieval/fts.py` | FTS5 + BM25 列加权；查询转义后 OR 连接，前缀匹配缓解驼峰问题；英文停用词 |
| Embedding | `retrieval/embeddings.py` | `EmbeddingProvider` 协议 + OpenAI 兼容实现；批量请求、维度一致性校验 |
| 向量库 | `retrieval/vector_store.py`、`vector_sync.py` | ChromaDB 单集合按项目隔离；余弦距离并校验生效；按 `content_hash` 对账同步，无改动不重复调用 |
| 混合检索 | `retrieval/fusion.py`、`services/search_service.py` | RRF 融合；距离上限过滤；检索模式与降级原因如实返回 |
| 上下文与引用 | `retrieval/context_builder.py`、`services/chat_service.py` | 字符预算裁剪；引用标签只替换服务端提供过的代码块，路径与行号来自索引 |
| LLM 客户端 | `llm/transport.py`、`llm/client.py` | 错误分为鉴权 / 限流 / 超时 / 连接 / 服务端 / 请求 / 上下文超长 / 响应格式；仅对可恢复错误重试 |
| 会话 | `db/models.py`、`api/routes/conversations.py` | 多轮会话持久化；历史按字符预算成对保留；schema 版本 2，支持从版本 1 升级 |

验收对照：

- **带路径和行号的回答**：通过。真实 HTTP 验收脚本对 RepoPilot 自身源码提问，回答中的引用形如 `[repopilot/retrieval/fts.py:169-176]`，并与索引中代码块的位置逐条核对一致。
- **不配 Key 时显示关键词检索**：通过。未配置任何密钥启动时，`/api/health`、`/api/config` 与检索响应的 `retrieval_mode` 均为 `keyword`，`vector_sync` 为 `null`；提问接口返回 `llm_not_configured` 并列出缺少的配置项。
- **检索命中率**：关键词检索在 21 题固定评测集上实测 Hit@1 = 20/21，Hit@3 = 21/21，Hit@5 = 21/21（`tests/evaluation/test_retrieval_quality.py`）。

真实验收使用的是本地的假模型服务（只验证调用链路，不具备语言理解能力），原因与由此带来的未验证项见 6。

## 5.2 阶段 3 实施结果（2026-12-27）

| 模块 | 位置 | 要点 |
|---|---|---|
| 状态与工具注册 | `agent/states.py`、`agent/registry.py`、`agent/tools/` | 10 个状态；注册时校验 Schema 本身；模型给出的参数先解析 JSON 再按 JSON Schema 校验，一律拒绝未知字段 |
| 9 个工具 | `agent/tools/code_tools.py`、`command_tools.py` | 只读工具通过 ProjectService / SearchService 访问索引，`read_file` 只读已索引文件；命令工具受项目信任开关控制，路径必须是已索引文件或仓库内目录 |
| 命令执行器 | `execution/runner.py` | pytest / ruff 以 `python -m` 固定参数运行并禁用缓存写入（仅避免工具自身的附带文件，不保证 pytest 不修改仓库，信任开关才是控制点）；参数白名单；`-k` 表达式单独限长；超时终止；输出按字节截断；git 只读 |
| 运行循环 | `agent/runner.py` | 系统提示含只读规则与提示注入声明；每一步立即写入 `agent_steps`；工具错误回传模型；连续失败、步数、时限、取消四类终止 |
| 任务服务 | `services/agent_service.py` | 后台线程执行；按 `after` 增量拉取；取消开关；服务重启后未完成的任务标记为失败 |
| 接口 | `api/routes/agent.py` | `POST /api/projects/{id}/agent/runs`（202）、`GET /api/agent/runs/{id}`、`GET .../steps?after=`、`POST .../cancel` |
| 数据 | `db/models.py`、`db/fts.py` | `agent_runs` / `agent_steps`，结构版本 3，支持从 1 / 2 升级 |
| 验收 | `scripts/accept_stage3.py` | 本地假模型服务 + 真实仓库（RepoPilot 自身源码） |

验收对照（`scripts/accept_stage3.py`，假模型按剧本回复，走真实 HTTP 与工具链路）：

- **Agent 自主选择工具完成分析**：通过。对 RepoPilot 自身源码提问后，Agent 依次调用 `search_code` → `read_file` → `search_references`，给出带路径行号的结论，状态 `done`。
- **轨迹可逐步查看**：通过。接口按 `after` 增量返回 7 步（3 次模型调用、3 次工具调用、1 次最终回答），每步含状态、工具名、参数、结果摘要与耗时；任务进行中即可看到状态。
- **异常情况可控**：通过。未知工具、错误参数都作为工具结果回传给模型并记录在轨迹中，模型修正后继续；模型响应期间取消，任务以 `cancelled` 结束且未执行任何工具；超时与步数上限由自动化测试覆盖（`tests/integration/test_agent_runner.py`）。
- **安全开关**：通过。项目未受信任时 `run_pytest` 返回权限错误；用户通过接口开启后，Agent 在真实仓库中运行 pytest 成功（`17 passed`）。

验收中发现并修正的问题：按符号名检索时，引用该符号的短测试函数按 BM25 会排到定义前面（下划线被分词，两者命中相同词）。现在整条查询是合法标识符时，名称完全相同的代码块优先，该优先级以固定加分计入 `score`，分数顺序与结果顺序一致。

## 5.3 阶段 4 实施结果（2026-12-27）

| 模块 | 位置 | 要点 |
|---|---|---|
| 数据 | `db/models.py`、`db/fts.py` | `change_sets` / `change_files`，结构版本 4，支持从版本 1 / 2 / 3 升级；`confirm_token` 把确认绑定到用户看到的那一版 Diff |
| Diff 生成 | `edit/diff_builder.py` | 只按 `\n` 切行，识别并保留原换行风格（LF / CRLF）与 BOM；无末尾换行的文件在 Diff 中补 `\ No newline at end of file` 标记；统计增删行数 |
| 修改计划 | `edit/planner.py` | 目标必须是仓库内已索引的 UTF-8 文件；`edits` 中的原文必须在文件中恰好出现一次，或用 `new_content` 给出整文件内容；没有实际变化的修改拒绝；单个变更集最多 20 个文件 |
| Git 状态 | `edit/git_state.py` | 解析 `git status --porcelain -z`；非 Git 仓库、目录不存在、git 不可用都返回 `is_repo=False`，不抛异常 |
| 应用器 | `edit/applier.py` | 先把原文件备份到 `<数据目录>/backups/<变更集 id>/`，再写临时文件并用 `os.replace` 原子替换，写后校验哈希；写入失败时用备份恢复本次已写入的文件；每个文件的结果（applied / unchanged / restored / write_failed / restore_failed / skipped_modified / backup_failed）如实记录 |
| 变更集服务 | `services/edit_service.py` | apply 的顺序：状态必须是 `pending` → 常量时间比对 `confirm_token` → 逐文件比对 `old_hash`（有文件已变化则整批拒绝、不写任何文件）→ Git 工作区不干净时需要 `confirm_dirty_worktree` → 备份 → 写入；失败结果在抛出异常前先提交到数据库 |
| 接口 | `api/routes/changes.py` | `POST/GET /api/projects/{id}/changesets`、`GET /api/changesets/{id}`、`POST .../apply`、`.../reject`、`.../rollback`、`GET /api/projects/{id}/git/status`；错误码：`invalid_confirm_token` 400，`stale_changeset` / `dirty_worktree` / `changeset_state_conflict` 409，`backup_failed` / `apply_failed` / `rollback_failed` 500 |
| 前端 | `web/index.html`、`web/css/app.css`、`web/js/app.js` | 原生 HTML / CSS / JS，hash 路由（项目列表、文件、问答、任务分析、修改与 Diff）；`main.py` 把 `web/` 挂载为静态目录；所有动态内容用 `textContent` 渲染；应用、恢复、删除都用两步确认按钮（首次点击变为“再次点击确认”，5 秒内再点击才执行），操作完成后重新从服务端加载状态 |
| 测试 | `tests/integration/test_edit_flow.py`、`tests/unit/test_diff_builder.py`、`tests/unit/test_git_state.py`、`test_db.py`、`test_api.py` | 22 项变更集流程测试，以及 Diff 生成器、Git 状态解析、版本 3→4 升级、静态文件与 schema 校验 |

验收对照（自动化测试 + 浏览器手工验收，浏览器验收用真实服务与本地假模型，见 `scripts/accept_stage4_server.py`）：

- **未确认前不写文件**：通过。创建变更集后磁盘内容不变，只有带正确 `confirm_token` 调用 apply 才会写入。
- **确认绑定到用户看到的那一版 Diff**：通过。`confirm_token` 在创建变更集时生成并随详情接口返回，应用时必须原样带回；令牌错误返回 400，重复应用返回 409 `changeset_state_conflict`。
- **文件在确认后发生变化时拒绝覆盖**：通过。生成 Diff 后外部修改或删除目标文件，apply 返回 409 `stale_changeset` 并列出发生变化的文件，没有任何文件被写入；浏览器中提示重新生成变更集。
- **失败时逐文件如实显示**：通过。备份失败时状态保持 `pending`，没有写入任何文件，可重试；应用失败时已恢复的、未写入的、恢复失败的文件分别列出，状态 `failed`，不可再应用或恢复；恢复失败时保持 `applied`，返回 500 并记录 `rollback_failed`，可重试；应用后又被外部修改的文件在恢复时跳过，状态保持 `applied` 并记录 `rollback_partial`。
- **浏览器全流程**：通过。导入仓库 → 查看文件 → 问答（回答引用 `[shop/auth.py:16-23]`）→ 提交任务并看到 5 步轨迹与最终回答 → 手动生成变更集 → 查看 Diff 与 before / after → 两步确认应用 → 从备份恢复；过期变更集在页面中点击应用被拒绝后，状态仍为“等待确认”，与服务端一致。
- **自动化测试覆盖的关键场景**：未确认不写文件、令牌错误、重复应用、文件变化与删除、脏工作区二次确认、备份失败、应用失败逐文件结果、部分恢复、恢复失败、拒绝、与任务的关联、404、删除项目级联。
- **全量测试**：449 项（448 通过、1 跳过符号链接），`ruff check` 与 `ruff format --check` 通过。

验收中发现并修正的问题：

- difflib 对没有末尾换行的最后一行不输出换行符，Diff 中两行会连在一起；现在对这类行补上 `\ No newline at end of file` 标记。
- 应用失败时的逐文件结果在抛出异常前没有提交，随请求会话回滚而丢失；现在先提交再抛出。
- `git status` 在仓库目录不存在时抛出未处理的异常；现在视为非仓库。
- 前端恢复后只刷新详情区，列表中的状态仍是旧值；现在操作完成后整体从服务端重新加载。

阶段 4 尚未实现、需要确定方案后再做的两项（见第 6 节）：Agent 任务如何产生变更集；浏览器中的“运行测试”入口。

## 5.4 阶段 5 实施结果（2026-12-27）

| 模块 | 位置 | 要点 |
|---|---|---|
| 端到端与错误场景 | `tests/integration/test_end_to_end.py` | 一条测试走完导入 → 问答 → 任务（含真实运行 pytest）→ 变更集 → 应用 → 重新索引 → 恢复 → 再次运行测试；并发应用同一变更集；任务执行中删除项目 |
| Agent 工具调用评测 | `repopilot/evaluation/agent_eval.py`、`scripts/eval_agent_tools.py`、`tests/evaluation/test_agent_tool_eval.py` | 6 个任务；按执行轨迹客观核对工具选择（每个要求给出一组可接受的工具）、文件命中、引用真实（引用路径必须是已索引文件）、任务完成与步数预算；支持重复运行与 JSON 输出 |
| 检索质量评测脚本 | `repopilot/evaluation/questions.py`、`scripts/eval_retrieval.py` | 21 题集与阈值移入包内供测试与脚本共用；支持关键词 / 混合两种模式，`--check` 低于阈值时非零退出 |
| 演示数据 | `repopilot/evaluation/sample_repo.py`、`scripts/make_demo_repo.py` | 示例仓库定义移入包内并统一 LF 写入；可生成带 pytest 用例的演示仓库；演示服务 `scripts/accept_stage4_server.py` 每次启动生成全新的演示仓库与数据目录 |
| README、安装说明、架构图、截图 | `README.md`、`docs/INSTALL_WINDOWS.md`、`docs/images/` | README 只描述已实现的功能并列出限制；Mermaid 架构图；6 张演示截图（项目列表、文件、问答、轨迹、Diff、已应用） |
| GitHub Actions | `.github/workflows/ci.yml` | windows-latest + Python 3.14：安装 → `ruff check` → `ruff format --check` → `pytest` |

验收对照：

- **补充错误场景测试**：通过。并发应用、任务执行中删除项目此前没有覆盖；并发测试抓到一个真实缺陷（见下）。
- **检索质量评测**：关键词检索在示例仓库上 Hit@1 = 20/21、Hit@3 = 21/21、Hit@5 = 21/21（`scripts/eval_retrieval.py --check`）。混合检索需要真实 Embedding 模型，脚本已支持，未在项目内运行。
- **Agent 工具调用评测**：评测脚本与题集已提供，并在本地假模型上验证了完整运行路径（按预期判定未通过、非零退出、JSON 落盘）；评测机制由 6 项自动化测试验证。真实模型的通过率需要配置模型后运行 `scripts/eval_agent_tools.py`，属于待评测项。
- **README 无未实现功能描述**：已对照实现逐项核对；“Agent 不自动产生修改”“页面没有运行测试入口”等未实现项写在限制中。
- **CI 全绿**：通过。推送后的首次运行（windows-latest，Python 3.14）中安装、`ruff check`、`ruff format --check`、`pytest` 四个步骤全部成功。
- **全量测试**：458 项（457 通过、1 跳过符号链接），`ruff check` 与 `ruff format --check` 通过。

阶段 5 中发现并修正的问题：

- **并发应用同一变更集时两个请求都成功**（真实缺陷）。两个请求同时应用时都能通过 `pending` 状态检查，后到请求的备份可能已是修改后的内容，恢复时会把修改写回。现在同一变更集的应用、恢复、拒绝在进程内串行执行，状态在锁内重新读取并在释放锁之前提交。由此明确：RepoPilot 只支持单进程运行。
- `POST /api/projects/{id}/changesets` 的请求体此前不接受 `run_id`（被静默忽略），与服务层、数据表和文档不一致；现在接受可选的 `run_id`，并对未知字段返回 400。
- 项目列表在窄屏下徽标与按钮被挤成竖排；卡片改为纵向布局。
- 示例仓库在 Windows 上此前以 CRLF 写入，相关测试的断言依赖了这一点；现在统一用 LF 写入，断言与平台无关。

## 6. 当前限制与风险

- FTS5 默认分词器把下划线当作分隔符，对 `snake_case` 标识符的单词查询友好；但驼峰命名不拆分，中文也不分词。阶段 2 未更换分词器，而是在查询侧对每项同时匹配原词与前缀（`"token" OR "token"*`）来缓解驼峰问题；`trigram` 分词器对中文的效果留待接入真实中文查询场景后对比。
- `run_pytest` 本质上是在执行仓库里的代码，无法做到完全沙箱。以“项目信任开关 + 用户显式开启”控制，详见 SECURITY_DESIGN.md。
- 相对导入解析依赖项目根目录即包根的假设；`src` 布局的项目需要正确识别 `src` 作为源码根。
- ChromaDB 依赖较重，首次安装约 1–2 分钟。
- **语义检索质量尚未评测**。自动化测试与真实验收都使用确定性的假 Embedding（词哈希），只能证明向量链路可用，不能说明真实模型下的检索效果。接入真实 Embedding 模型后需要补一轮混合检索对比评测。
- **`EMBEDDING_MAX_DISTANCE` 默认值 0.75 未经真实模型校准**。该值直接决定“无关问题是否得到空证据”，不同模型的距离分布差别很大，接入真实模型后应先查看检索结果中的 `distance` 字段再调整。
- **中文查询**：FTS5 的 `unicode61` 分词器不切分中文，中文问题只能靠其中夹杂的英文标识符命中；向量检索不受此限制，但需要真实的、支持中文的 Embedding 模型。
- **追问不重写查询**。多轮对话中每一轮都直接用用户原话检索，“那它在哪里被调用”这类依赖上下文的追问检索效果有限；历史消息只用于模型生成回答。
- **回答质量未评估**。验收只确认了引用的路径与行号真实存在，模型是否正确理解代码、是否答对问题，需要接入真实模型后人工评估。
- **Agent 的工具选择能力未评测**。阶段 3 的验收用按剧本回复的假模型，只证明“模型一旦决定调用某个工具，程序就能正确执行、记录并约束它”。阶段 5 提供了评测脚本 `scripts/eval_agent_tools.py` 与 6 个任务的题集，但真实模型的通过率需要配置模型后运行，项目内没有这个数字；回答内容是否正确仍需人工抽查。
- **CI 只在 Windows 上配置**。`.github/workflows/ci.yml` 只包含 windows-latest，已在 GitHub 上运行通过；Linux / macOS 没有运行过测试，路径相关测试在其他系统上的行为未验证。
- **Agent 没有上下文预算控制**。单个工具结果上限 20 KB，但 24 步累计仍可能超出模型上下文；超出时任务以 `llm_context_length_exceeded` 失败，不会静默截断对话。
- **`run_pytest` / `run_ruff` 使用 RepoPilot 的虚拟环境解释器**。被分析项目自己的依赖若未安装在该环境中，测试可能无法导入；v1 不提供按项目指定解释器的配置。
- **取消不能中断进行中的模型请求**。取消在下一个检查点生效（循环边界、每次工具调用之前），等待模型返回的这段时间任务仍显示为进行中。
- **取消开关只在当前进程内有效**。服务重启后未完成的任务会被标记为失败（`interrupted`），不能续跑。
- **Agent 任务不会产生变更集**。阶段 4 的变更集只能由用户通过 `POST /api/projects/{id}/changesets`（页面中的“手动提出修改”表单）创建；Agent 任务只做分析并给出文字结论。让 Agent 直接提出修改需要改动工具清单或任务接口，方案待定。
- **页面中没有“运行测试”入口**。运行 pytest / ruff 目前只能通过 Agent 任务触发（项目已开启信任开关时），页面上的信任开关只控制 Agent 能否调用这两个工具。
- **浏览器中的“取消任务”没有在验收中覆盖**。验收用的假模型即时回复，任务在页面加载完成前就已结束；取消逻辑由接口自动化测试覆盖（`tests/integration/test_agent_api.py`）。
- **变更集只支持修改已索引的 UTF-8 文本文件**。不支持新建、删除、重命名文件，也不支持二进制或非 UTF-8 文件；新建文件涉及新的路径安全规则，v1 不做。
- **备份文件不随删除自动清理**。备份保存在 `<数据目录>/backups/<变更集 id>/`，删除项目会删除数据库中的变更集记录，但不会删除磁盘上的备份目录，需要用户自行清理。
- **恢复只覆盖应用后没有被再次修改的文件**。文件在应用后又被编辑过时，恢复会跳过该文件并保持 `applied` 状态，避免覆盖用户后续的修改。
- **应用 / 恢复的并发保护只在单进程内有效**。同一变更集的这几个操作由进程内的锁串行化；用多个 worker 进程启动服务（或多个服务实例共用一个数据目录）时，这把锁不起作用，RepoPilot 不支持这种部署方式。
- **自动化端到端测试只覆盖进程内接口链路**，没有浏览器自动化测试；浏览器中的操作流程在阶段 4 用真实服务 + 假模型手工走通。
- ChromaDB 依赖的遥测库在 Python 3.14 下有弃用警告（`asyncio.iscoroutinefunction`），不影响功能，待上游更新。

## 7. 设计自审记录

阶段 0 完成后对四份文档做了一轮审查，结论如下。

### 7.1 审查中发现并已修正的问题

| 问题 | 说明 | 修正 |
|---|---|---|
| FTS5 分词配置错误 | 初稿用 `tokenchars '_'`，实测会导致搜 `login` 无法命中 `user_login` | 改为默认分词，实测数据见 DATABASE_DESIGN.md |
| 命令白名单含写操作 | 初稿允许 `ruff --fix`，会让 Agent 工具绕过确认机制直接改文件 | 移除；白名单只含只读参数 |
| 安全文档有多余字段 | `CommandSpec` 中无意义的 `needs_int` 字段 | 删除 |
| 冗余列 | `import_edges.is_relative` 与 `level > 0` 表达同一信息 | 删除 |

### 7.2 过度设计检查

| 项 | 判断 | 理由 |
|---|---|---|
| 代码块与符号分表 | 合并为一张表 | 同一份代码存两遍没有收益 |
| 异步 SQLAlchemy / 后台任务队列 | 不引入 | 单机本地 SQLite，索引为秒级 |
| LangGraph / 多 Agent | 不引入 | 一个循环 + 状态枚举足够；有明确收益时再评估 |
| Alembic 迁移 | 不引入 | 用 `PRAGMA user_version` + 顺序脚本，足够且透明 |
| SSE 流式输出 | 不引入 | 轮询 `agent_steps` 即可满足可观察性 |
| ChromaDB | 保留但延迟导入 | 用户明确要求且已熟悉；纯关键词模式下不加载 |

### 7.3 功能重复检查

- `search_code`（工具）与 `POST /search`（API）共用同一个 `SearchService`，不是两套实现。
- `get_symbol` 与 `GET /symbols/{qualified_name}` 共用同一查询函数。
- 文件读取：扫描器、`read_file` 工具、文件内容 API 都走 `core/paths.py` 的同一校验入口。

### 7.4 保留的已知风险

1. **pytest 执行即运行仓库代码**，无沙箱。以默认关闭的信任开关控制，文档中如实说明。
2. **提示注入只能缓解不能根除**，依赖路径校验、白名单、用户确认三道硬约束兜底。
3. **AST 解析范围**：嵌套函数（函数内定义的函数）不单独生成代码块，其内容包含在外层函数块中，避免重叠切块。按“外层定义”归属是合理取舍，但 `get_symbol` 无法直接定位嵌套函数。
4. **驼峰命名不被 FTS5 拆分**，搜 `login` 无法命中 `LoginView`。阶段 2 可通过查询时同时检索符号名前缀来缓解。
5. **全限定名的模块路径依赖源码根识别**（`src` 布局），识别错误会导致 `qualified_name` 不准确，但不影响按文件和行号的检索。

## 8. 后续计划（v1.0 之后）

tree-sitter 多语言 AST；SSE 流式输出；后台索引任务；`trigram` 中文分词评测；Docker 一键启动；VS Code 插件。
