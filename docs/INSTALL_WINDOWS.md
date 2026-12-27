# 在 Windows 上安装与运行 RepoPilot

## 环境要求

- Windows 10 / 11，Python 3.14（安装时勾选“Add python.exe to PATH”更方便，但不是必须；下面统一用 `py -3.14`）。
- 不需要 Node.js、数据库服务或 Docker。
- Git 可选：只有被导入的仓库本身是 Git 仓库时，RepoPilot 才会在应用修改前检查工作区状态。

> 注意：如果电脑上装有 MSYS2 / MinGW，PowerShell 里的 `python` 可能指向那一套解释器，它不能用于本项目。
> 请始终使用 `py -3.14` 或 `.venv\Scripts\python.exe`。

## 安装

在项目根目录执行：

```powershell
py -3.14 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

`[dev]` 包含 pytest 与 ruff（开发与测试用）。只使用不开发时可以省略：

```powershell
.venv\Scripts\python.exe -m pip install -e .
```

安装包含 ChromaDB（向量库），首次安装约 1–2 分钟；不使用混合检索时它不会被加载。

这些命令不会修改系统 PATH 或任何全局环境变量，所有内容都安装在项目的 `.venv` 目录中。

## 配置模型（可选）

不配置任何模型也可以导入仓库、建立索引、浏览文件和使用关键词检索。

需要问答与 Agent 任务时，把 `.env.example` 复制为 `.env`，填写三项：

```ini
LLM_API_KEY=你的密钥
LLM_BASE_URL=https://你的模型服务/v1
LLM_MODEL=模型名称
```

任何 OpenAI 兼容接口都可以，包括本地部署的模型。需要混合检索（全文 + 向量）时再填写 `EMBEDDING_*` 三项，
并把 `RETRIEVAL_MODE` 设为 `hybrid`。`.env` 已被 `.gitignore` 排除，不要把真实密钥提交到仓库。

## 启动

```powershell
.venv\Scripts\repopilot.exe
```

或者：

```powershell
.venv\Scripts\python.exe -m repopilot.main
```

浏览器打开 <http://127.0.0.1:8000/>；接口文档在 <http://127.0.0.1:8000/api/docs>。
服务只监听本机，局域网中的其他电脑无法访问。

数据目录默认是启动时工作目录下的 `data/`（数据库、向量库、备份），可以通过 `.env` 中的 `REPOPILOT_DATA_DIR`
指定其他位置（相对于启动时的工作目录，或绝对路径）。

## 导入仓库并使用

1. 在“导入仓库”中填写本地仓库目录的绝对路径，点击“导入并索引”。索引在后台同步完成，页面会显示文件数与代码块数。
2. “文件”页浏览已索引的文件；“代码问答”用自然语言提问，回答中的引用可以直接对应到代码位置。
3. “任务分析”提交一个研发任务（例如“分析登录失败的原因并给出修改建议”），Agent 会自主检索、读文件并给出结论，
   执行过程逐步显示，期间可以取消。
4. “修改与 Diff”中填写路径、原文与新文本生成变更集，查看 Diff 后点击两次“确认应用”才会写入文件；
   应用后可以“从备份恢复”。文件在生成 Diff 之后被改动过时，应用会被拒绝，需要重新生成变更集。

“允许运行 pytest / ruff”是按项目开启的开关：开启后 Agent 才能调用 `run_pytest` / `run_ruff`。
运行 pytest 等同于执行这个仓库里的代码，请只对可信仓库开启。

## 不配置模型时的演示模式

```powershell
.venv\Scripts\python.exe scripts\accept_stage4_server.py
```

会同时启动一个按剧本回复的本地假模型和 RepoPilot（<http://127.0.0.1:8767/>），并生成一个演示仓库，
启动时会打印仓库路径。也可以单独生成演示仓库：`.venv\Scripts\python.exe scripts\make_demo_repo.py demo-repo`。

## 运行测试与代码检查

```powershell
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m ruff format --check .
```

在 Windows 上，创建符号链接需要的特权默认没有，因此有一个符号链接相关的测试会被跳过（显示为 `1 skipped`），
这是预期行为。

## 常见问题

**`python` 命令报错或指向奇怪的路径**
PowerShell 里的 `python` 可能是 MSYS2 / MinGW 的解释器。请使用 `py -3.14` 或 `.venv\Scripts\python.exe`。

**`py -3.14` 找不到 Python**
从 python.org 下载并安装 3.14，安装后重新打开 PowerShell。

**pip 安装 ChromaDB 很慢或失败**
ChromaDB 依赖较多，请耐心等待；若网络不稳定，可以设置 pip 镜像后重试（这是 pip 的配置，不影响系统环境变量）。

**端口 8000 被占用**
在 `.env` 中修改 `REPOPILOT_PORT`。

**如何重置全部数据**
停止服务后删除数据目录（默认 `data/`）。注意备份也在该目录中，删除后将无法从备份恢复已应用的修改。
