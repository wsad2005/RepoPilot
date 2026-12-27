# RepoPilot 数据库设计（DATABASE_DESIGN）

> 阶段 0 设计稿 · 2026-12-27
> 引擎：SQLite 3.53（含 FTS5）· ORM：SQLAlchemy 2.x · 文件：`data/repopilot.db`

## 1. 实体关系

```
projects 1 ─── n files 1 ─── n code_chunks 1 ─── 1 code_chunks_fts (FTS5)
                     │                 │
                     │                 └── ChromaDB 向量（id = "chunk:<chunk_id>"）
                     │
                     ├── n import_edges (from_file_id)
                     └── n conversations 1 ─── n messages          [阶段 2]
                     ├── n agent_runs   1 ─── n agent_steps        [阶段 3]
                     └── n change_sets  1 ─── n change_files        [阶段 4]
```

约定：主键为自增整数 `id`；时间为 UTC ISO 字符串；布尔以整数 0/1 存储；所有外键开启 `ON DELETE CASCADE`，并在每次连接时执行 `PRAGMA foreign_keys=ON`（SQLite 默认关闭）。

## 2. 阶段 1 表结构

### 2.1 projects（项目）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | |
| name | TEXT | NOT NULL | 显示名，默认取目录名 |
| root_path | TEXT | NOT NULL UNIQUE | 解析后的绝对路径（规范形式） |
| trust_code_execution | INTEGER | NOT NULL DEFAULT 0 | 用户是否允许在该项目运行 pytest / ruff |
| created_at | TEXT | NOT NULL | |
| updated_at | TEXT | NOT NULL | |
| last_indexed_at | TEXT | NULL | 最近一次索引完成时间 |
| file_count | INTEGER | NOT NULL DEFAULT 0 | 冗余计数，便于列表展示 |
| chunk_count | INTEGER | NOT NULL DEFAULT 0 | |

`root_path` 唯一：同一目录不能重复导入。

### 2.2 files（文件）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | |
| project_id | INTEGER | FK → projects.id, NOT NULL | |
| rel_path | TEXT | NOT NULL | 相对仓库根的 POSIX 风格路径 |
| suffix | TEXT | NOT NULL | 如 `.py` |
| size_bytes | INTEGER | NOT NULL | |
| content_hash | TEXT | NOT NULL | 文件内容 sha256，增量索引依据 |
| parse_status | TEXT | NOT NULL | `ok` / `fallback`（语法错误降级为文本切块）/ `text` |
| indexed_at | TEXT | NOT NULL | |

唯一约束：`(project_id, rel_path)`。索引：`(project_id, content_hash)` 便于增量对比。

### 2.3 code_chunks（代码块 = 符号）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | |
| project_id | INTEGER | FK → projects.id, NOT NULL | 冗余，便于按项目过滤 |
| file_id | INTEGER | FK → files.id, NOT NULL | |
| lang | TEXT | NOT NULL | `python` / `text` |
| kind | TEXT | NOT NULL | `module` / `class` / `function` / `method` / `text` |
| name | TEXT | NULL | 符号名，如 `upload_file` |
| qualified_name | TEXT | NULL | 全限定名，如 `services/auth.login`，文本块为空 |
| start_line | INTEGER | NOT NULL | 1 起始 |
| end_line | INTEGER | NOT NULL | 包含 |
| content | TEXT | NOT NULL | 代码原文 |
| content_hash | TEXT | NOT NULL | |
| signature | TEXT | NULL | JSON：参数列表与返回注解 |
| docstring | TEXT | NULL | |
| parent | TEXT | NULL | 方法所属的全限定类名 |

唯一约束：`(file_id, kind, start_line)`。索引：`(project_id, qualified_name)`、`(project_id, kind)`。

**全限定名规则**：模块路径由相对路径得出（`src/pkg/mod.py` → `pkg.mod`，需识别 `src` 根）；类为 `模块.类名`；方法为 `模块.类名.方法名`；函数为 `模块.函数名`。同文件内重名定义（如条件分支里的两个同名函数）以 `qualified_name + start_line` 区分，查询接口允许传 `start_line` 消歧。

### 2.4 code_chunks_fts（FTS5 全文索引）

```sql
CREATE VIRTUAL TABLE code_chunks_fts USING fts5(
    name, qualified_name, docstring, content,
    content = 'code_chunks', content_rowid = 'id',
    tokenize = 'unicode61'
);
```

- 采用 **external content** 模式，正文只存一份在 `code_chunks` 中，FTS 表只存倒排索引。
- **使用默认分词行为（下划线是分隔符），不做自定义。** 实测对比：

  | 查询 | 默认分词 | `tokenchars '_'` |
  |---|---|---|
  | `login` | 命中 `user_login` | 无结果 |
  | `upload` | 命中 `upload_file` | 无结果 |

  用户常以自然语言单词提问，而下划线作为分隔符能让 `user_login` 被拆成 `user` 和 `login`，与这类查询匹配。代价是搜 `user_login` 时按两个词处理（仍可命中）。驼峰命名（`LoginView`）默认不拆分，属于已知限制。
- 用触发器保持同步：`code_chunks` 的 INSERT / UPDATE / DELETE 触发对应 FTS 行操作。增量索引删除旧块时无需手工维护 FTS。
- BM25 排序加权：`bm25(code_chunks_fts, 8.0, 4.0, 2.0, 1.0)`，符号名命中权重最高——用户搜“login”时，名为 `login` 的函数应排在仅注释里提到 login 的块之前。已验证该 SQLite 版本支持列权重参数。
- 查询词一律转义为双引号短语，防止 FTS5 语法字符（`-`、`"`、`*`、`(`）导致语法错误。

### 2.5 import_edges（导入关系）

| 列 | 类型 | 约束 | 说明 |
|---|---|---|---|
| id | INTEGER | PK | |
| project_id | INTEGER | FK, NOT NULL | |
| from_file_id | INTEGER | FK → files.id, NOT NULL | 发起导入的文件 |
| line | INTEGER | NOT NULL | 导入语句所在行 |
| module | TEXT | NOT NULL | 原始模块名，如 `.utils` 或 `pkg.services.auth` |
| level | INTEGER | NOT NULL | 相对导入层级，0 表示绝对导入 |
| resolved_file_id | INTEGER | FK → files.id, NULL | 解析到项目内文件时非空 |

`level > 0` 即表示相对导入，不另设布尔列。

解析规则：
- 绝对导入 `import a.b.c` / `from a.b import c`：尝试 `a/b/c.py`、`a/b/c/__init__.py`，以及 `src/a/b/c.py`（兼容 src 布局）。
- `from X import Y`：优先把 `Y` 当作子模块查找 `X/Y.py`，找不到再把 `X` 本身当作目标。例如 `from . import b` 解析到 `pkg/b.py`，`from .models import User` 解析到 `pkg/models.py`。
- 相对导入 `from .x import y`：根据当前文件的包路径上溯 `level` 级。
- 解析不到 → `resolved_file_id` 为空（标准库或第三方），仍保留记录，供“外部依赖分析”使用。
- 只有已索引的文件才能成为解析目标；指向已删除文件的导入边由数据库自动置空。

## 3. 阶段 2 表结构

### conversations / messages

| conversations | | messages | |
|---|---|---|---|
| id | PK | id | PK |
| project_id | FK → projects.id，级联删除 | conversation_id | FK → conversations.id，级联删除 |
| title | TEXT，取首条提问的前 40 个字符 | role | `user` / `assistant` |
| created_at / updated_at | | content | TEXT |
| | | retrieval_mode | `keyword` / `hybrid`，仅回答消息填写，记录**当时实际使用**的检索模式 |
| | | citations | JSON：`[{label, chunk_id, rel_path, start_line, end_line, name}]` |
| | | context_chunks | JSON：作为证据提供给模型的代码块 id 列表 |
| | | prompt_tokens / completion_tokens | 模型返回的用量 |
| | | created_at | |

删除项目时，会话与消息随 `projects` 级联删除。

### ChromaDB 集合

- 名称：`code_chunks`，持久化目录 `<数据目录>/chroma/`；所有项目共用一个集合
- id：代码块 id 的字符串形式（如 `"229"`）
- embedding：由 EmbeddingProvider 生成，集合本身不配置 Embedding 函数
- document：Embedding 输入文本（文件路径、符号类型与名称、文档字符串、代码正文，截断到 4000 字符）
- metadata：`project_id`、`content_hash`、集合级 `embedding_model` 与 `distance_metric`
- 距离度量：余弦（`1 - 余弦相似度`）。创建后校验实际生效的度量；更换模型或度量时自动清空重建
- 查询时按 `project_id` 过滤；删除项目时按 `project_id` 删除全部向量
- 同步策略：导入 / 重索引在数据库事务提交后，按 `chunk id + content_hash` 与向量库对账，只对缺失或变化的代码块调用 Embedding，并删除已不存在的代码块的向量。向量库不是事务性的，所以向量同步失败不影响索引结果，而是在 `vector_sync.error` 中报告，下次重新索引时补齐

### 向量索引与数据库的一致性

向量库不在 SQLite 事务内。索引成功而向量同步失败时，向量索引会落后于代码；此时检索响应附带 `vector_index_stale` 警告，重新索引即可补齐。

## 4. 阶段 3 表结构

### agent_runs / agent_steps

| agent_runs | | agent_steps | |
|---|---|---|---|
| id | PK | id | PK |
| project_id | FK | run_id | FK → agent_runs.id |
| task | TEXT 用户任务 | seq | INTEGER 步骤序号 |
| status | 8.1 节状态 | state | 该步所处状态 |
| step_count | INTEGER | tool_name | TEXT NULL |
| final_answer | TEXT NULL | arguments | JSON NULL |
| error | TEXT NULL | result | TEXT NULL（已截断） |
| started_at / finished_at | | truncated | INTEGER |
| | | duration_ms | INTEGER |
| | | created_at | |

索引：`(run_id, seq)`，前端用 `?after=seq` 增量拉取。

## 5. 阶段 4 表结构

### change_sets / change_files

| change_sets | | change_files | |
|---|---|---|---|
| id | PK | id | PK |
| project_id | FK | change_set_id | FK |
| run_id | FK NULL，来源任务 | rel_path | TEXT，与 change_set_id 联合唯一 |
| title / plan | TEXT 标题与修改计划 | old_hash | 生成 Diff 时文件内容的哈希 |
| status | `pending` / `applied` / `rejected` / `rolled_back` / `failed` | new_hash | 将要写入内容的哈希，写后校验 |
| confirm_token | TEXT，应用时必须原样带回 | diff_text | unified diff |
| backup_dir | TEXT NULL，应用时的备份目录 | old_content / new_content | 界面展示的 before / after |
| error | TEXT NULL（JSON：`code`、`message`、`files`、`summary`） | encoding | `utf-8` 或 `utf-8-sig`（保留 BOM） |
| created_at / updated_at / applied_at | | backup_path | TEXT NULL，应用后填写 |

`old_hash` 用于应用前检测过期：文件在生成 Diff 后被改动，则拒绝应用。`confirm_token` 与 Diff 一起返回给前端，应用时原样带回，用来把用户的确认绑定到其看到的那一版 Diff。`error` 记录应用或恢复失败时的逐文件结果，便于界面如实显示哪些文件已变更、哪些未变更。

## 6. 迁移与版本

- 单机 SQLite，不引入 Alembic。`PRAGMA user_version` 记录 schema 版本，启动时逐级升级：先按当前模型建出缺失的表，再执行该版本需要的手工步骤。
- 阶段 1 建 4 张表 + FTS + 触发器，版本号 1；阶段 2 增加 `conversations`、`messages`，版本号 2；阶段 3 增加 `agent_runs`、`agent_steps`，版本号 3；阶段 4 增加 `change_sets`、`change_files`，版本号 4。新增表只涉及建表与外键，升级时按模型补建缺失的表即可。
- 版本号比程序新（用旧版程序打开新数据库）时拒绝启动，避免旧代码在新 schema 上写出不一致的数据。
- 数据库初始化在 FastAPI 启动事件中执行（`Base.metadata.create_all` + 原生 SQL 建 FTS 与触发器）。

## 7. 完整性保证

| 场景 | 保证 |
|---|---|
| 删除项目 | 级联删除 files / chunks（FTS 由触发器同步）/ edges，并删除对应向量 |
| 文件修改 | 同一事务内删旧块、插新块 |
| 文件删除 | 删除 files 行 → 级联删块 → 触发器删 FTS |
| 索引中途异常 | 整个项目的索引在一个事务内，失败回滚到索引前状态；向量同步在事务提交后才执行 |
| 向量同步中途异常 | 已写入的向量与代码一致，未写入的在下次重新索引时补齐，不会产生指向错误代码的向量 |
| 文件读取与索引不一致 | 读取内容时重新计算哈希并与 `files` 表比对，不一致时提示重新索引 |
