# RepoPilot

本地运行的 AI 代码库理解与研发任务助手：导入一个本地代码仓库，RepoPilot 建立代码索引，
你可以用自然语言提问、让 Agent 自主检索代码并完成分析任务，并在确认后把修改应用到文件、随时从备份恢复。

- **代码索引**：扫描仓库、解析 Python AST、按函数 / 类切块、提取导入关系，支持增量索引。
- **检索与问答**：SQLite FTS5 全文检索，可选接入 Embedding 做混合检索；回答中的引用带真实路径与行号。
- **Agent 任务**：模型在 9 个只读 / 受控工具中自主选择，执行轨迹逐步可见，可随时取消。
- **修改流程**：先生成 Diff，由用户确认后才写入文件；写入前备份，应用失败与恢复结果逐文件如实显示。
- **安全默认值**：不配置模型密钥时也能导入、索引和关键词检索；运行 pytest / ruff 需要用户按项目显式开启；服务只监听本机。

## 界面

| 项目列表 | 文件浏览 |
|---|---|
| ![项目列表](docs/images/01-projects.png) | ![文件浏览](docs/images/02-files.png) |

| 代码问答（带引用） | Agent 执行轨迹 |
|---|---|
| ![代码问答](docs/images/03-chat.png) | ![执行轨迹](docs/images/04-agent-trace.png) |

| 变更集 Diff（等待确认） | 确认后已应用，可从备份恢复 |
|---|---|
| ![Diff](docs/images/05-diff.png) | ![已应用](docs/images/06-applied.png) |

截图来自内置的演示模式（本地假模型），演示仓库由 `scripts/make_demo_repo.py` 生成。

## 快速开始（Windows）

需要 Python 3.14（`py -3.14`）。详细步骤与常见问题见 [docs/INSTALL_WINDOWS.md](docs/INSTALL_WINDOWS.md)。

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\repopilot.exe
```

浏览器打开 <http://127.0.0.1:8000/>，在“导入仓库”中填写一个本地仓库目录即可。
不配置模型时可以导入、索引、浏览文件并使用关键词检索；要使用问答与 Agent 任务，复制 `.env.example` 为 `.env`
并填写 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`（任何 OpenAI 兼容接口，可以是本地部署的模型）。

不想用自己的仓库？生成一个演示仓库：

```powershell
.venv\Scripts\python.exe scripts\make_demo_repo.py demo-repo
```

然后导入 `demo-repo` 目录。演示仓库自带一个 pytest 用例，导入时勾选“允许运行 pytest / ruff”后，
Agent 的 `run_pytest` 工具就可以运行它。

内置演示模式（不需要模型密钥，用按剧本回复的本地假模型驱动完整界面）：

```powershell
.venv\Scripts\python.exe scripts\accept_stage4_server.py
```

启动时会打印演示仓库路径，在 <http://127.0.0.1:8767/> 导入该路径即可；以 `[task]` 开头提交任务可以看到
“检索 → 读文件 → 结论”的轨迹。

## 配置

配置来自环境变量或项目根目录的 `.env`（见 `.env.example`）。`.env` 已被 `.gitignore` 排除，不要提交真实密钥。

| 配置 | 说明 |
|---|---|
| `REPOPILOT_DATA_DIR` | 数据目录（数据库、向量库、备份），默认 `data/`（相对于启动时的工作目录） |
| `REPOPILOT_HOST` / `REPOPILOT_PORT` | 监听地址，默认 `127.0.0.1:8000`，仅本机可访问 |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` | 问答与 Agent 使用的大模型（OpenAI 兼容接口）；三项齐全才启用 |
| `RETRIEVAL_MODE` | `keyword`（仅全文检索）或 `hybrid`（全文 + 向量）；未配置 Embedding 时自动退回 `keyword` 并明确显示 |
| `EMBEDDING_API_KEY` / `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL` | 混合检索用的 Embedding 服务（OpenAI 兼容接口） |
| `AGENT_MAX_STEPS` / `AGENT_TIMEOUT_SECONDS` | 单个 Agent 任务的步数与时限上限 |

配置了模型服务后，被检索到的代码片段会发送到所配置的服务；不配置时 RepoPilot 不发起任何对外请求。

## 工作方式

```mermaid
flowchart LR
    UI["浏览器界面<br/>原生 HTML / CSS / JS（web/）"]
    subgraph Service["RepoPilot 服务（FastAPI，单进程）"]
        API["REST API"]
        Chat["问答服务"]
        Agent["Agent 循环<br/>状态机 + 工具注册表（9 个工具）"]
        Edit["变更集服务<br/>Diff → 确认 → 应用 → 恢复"]
        Search["检索服务<br/>FTS5 + 向量，RRF 融合"]
        Index["索引器<br/>扫描 / AST 切块 / 导入关系"]
        Runner["命令执行器<br/>pytest / ruff / git 只读"]
    end
    DB[("SQLite<br/>代码块 + FTS5 + 会话 + 任务 + 变更集")]
    Vec[("ChromaDB<br/>可选")]
    Repo[("本地代码仓库")]
    LLM["模型服务<br/>OpenAI 兼容接口"]
    UI --> API
    API --> Chat & Agent & Edit
    Chat --> Search
    Agent --> Search
    Agent --> Runner
    Index --> Repo
    Index --> DB
    Search --> DB & Vec
    Edit --> Repo
    Chat & Agent --> LLM
    Index -. 向量同步 .-> LLM
```

几个关键设计（细节见 `docs/` 下的设计文档）：

- **引用来自索引而不是模型**：模型只用 `[C1]` 这样的标签引用代码，路径与行号由服务端根据索引替换；
  回答里的每一处引用都能在索引中找到对应的代码块。
- **Agent 只能调用注册过的工具**：工具参数按 JSON Schema 校验；`read_file` 只能读取已索引的文件；
  运行 pytest / ruff 只允许白名单参数，且只对用户开启了信任开关的项目生效。
- **确认绑定到看到的那一版 Diff**：每个变更集带有随机确认令牌；应用前逐文件比对生成 Diff 时的哈希，
  文件此后有任何变化就拒绝覆盖并提示重新生成。应用前先备份，写入采用临时文件 + 原子替换；
  失败时逐文件记录结果，不把部分成功显示为全部成功。

## 开发

```powershell
.venv\Scripts\python.exe -m pytest                      # 全量测试（含真实运行 pytest 的集成测试）
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m ruff format --check .
```

评测脚本（题集与阈值在 `src/repopilot/evaluation/`）：

```powershell
.venv\Scripts\python.exe scripts\eval_retrieval.py --check           # 关键词检索 Hit@1/3/5
.venv\Scripts\python.exe scripts\eval_retrieval.py --mode hybrid     # 混合检索（需配置 Embedding）
.venv\Scripts\python.exe scripts\eval_agent_tools.py --repeat 3      # Agent 工具选择评测（需配置模型）
```

API 文档由 FastAPI 自动生成：`/api/docs`。

## 已知限制

- 只解析 Python 代码结构；其他文本文件按行切块，二进制文件不索引。
- 中文查询不做分词，关键词检索只能靠查询中的英文标识符命中；混合检索需要支持中文的 Embedding 模型。
- 真实模型下的检索质量、工具选择与回答质量没有在项目内评测（自动化测试与演示模式都使用假模型），
  评测脚本已提供，需自行配置模型后运行。
- Agent 任务只做分析，不会自动产生修改；变更集目前由用户在页面中手动提出。
- 变更集只支持修改已索引的 UTF-8 文本文件，不支持新建、删除、重命名文件。
- 运行 pytest 等同于执行仓库代码，没有沙箱，请只对可信仓库开启信任开关。
- 没有身份认证，只能本机单用户使用，不要暴露到公网；应用与恢复的并发保护只在单进程内有效。
- 更完整的限制说明见 `docs/PROJECT_PLAN.md` 第 6 节。

## 目录结构

```
src/repopilot/        服务端
  api/                REST 接口
  indexing/           扫描、AST 解析、切块、索引
  retrieval/          全文检索、Embedding、向量库、融合、上下文组装
  llm/                OpenAI 兼容接口客户端
  agent/              状态机、工具注册表、9 个工具
  execution/          命令执行器
  edit/               Diff 生成、修改计划、Git 状态、应用器
  services/           项目、检索、问答、任务、变更集服务
  db/                 SQLite 模型与 FTS5
  evaluation/         评测题集与示例仓库
web/                  前端（原生 HTML / CSS / JS，无构建步骤）
scripts/              演示数据、评测脚本、演示服务
tests/                单元、集成、评测测试
docs/                 设计文档、安装说明、截图
```

## 许可证

MIT
