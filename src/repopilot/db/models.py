"""ORM 模型。表结构见 docs/DATABASE_DESIGN.md。"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow_iso() -> str:
    """统一的 UTC 时间戳写法（ISO 8601，秒级）。SQLite 中以文本存储。"""
    return datetime.now(UTC).isoformat(timespec="seconds")


class Base(DeclarativeBase):
    pass


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    root_path: Mapped[str] = mapped_column(unique=True)
    trust_code_execution: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(default=utcnow_iso)
    last_indexed_at: Mapped[str | None]
    file_count: Mapped[int] = mapped_column(default=0)
    chunk_count: Mapped[int] = mapped_column(default=0)

    files: Mapped[list[File]] = relationship(
        back_populates="project", cascade="all, delete-orphan", passive_deletes=True
    )


class File(Base):
    """仓库中的一个已索引文件。"""

    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("project_id", "rel_path", name="uq_files_project_path"),
        Index("ix_files_project_hash", "project_id", "content_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    rel_path: Mapped[str]
    suffix: Mapped[str]
    size_bytes: Mapped[int]
    content_hash: Mapped[str] = mapped_column(String(64))
    # ok = 结构化解析成功；fallback = Python 语法错误，降级为文本切块；text = 非 Python 文本文件
    parse_status: Mapped[str]
    indexed_at: Mapped[str] = mapped_column(default=utcnow_iso)

    project: Mapped[Project] = relationship(back_populates="files")
    chunks: Mapped[list[CodeChunk]] = relationship(
        back_populates="file", cascade="all, delete-orphan", passive_deletes=True
    )


class CodeChunk(Base):
    """代码块。对 Python 文件而言同时就是符号定义。"""

    __tablename__ = "code_chunks"
    __table_args__ = (
        UniqueConstraint("file_id", "kind", "start_line", name="uq_chunks_file_kind_line"),
        Index("ix_chunks_project_qname", "project_id", "qualified_name"),
        Index("ix_chunks_project_kind", "project_id", "kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    lang: Mapped[str]
    # module / class / function / method / text
    kind: Mapped[str]
    name: Mapped[str | None]
    qualified_name: Mapped[str | None]
    start_line: Mapped[int]
    end_line: Mapped[int]
    content: Mapped[str]
    content_hash: Mapped[str] = mapped_column(String(64))
    signature: Mapped[str | None]  # JSON
    docstring: Mapped[str | None]
    parent: Mapped[str | None]

    file: Mapped[File] = relationship(back_populates="chunks")


class ImportEdge(Base):
    """一条 import 语句。resolved_file_id 为空表示目标不在本项目内（标准库或第三方）。"""

    __tablename__ = "import_edges"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    from_file_id: Mapped[int] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    line: Mapped[int]
    module: Mapped[str]
    # 相对导入的层级：from . import x 为 1，from .. import x 为 2；绝对导入为 0
    level: Mapped[int]
    resolved_file_id: Mapped[int | None] = mapped_column(
        ForeignKey("files.id", ondelete="SET NULL")
    )


class Conversation(Base):
    """围绕一个项目进行的多轮问答会话。"""

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    title: Mapped[str]
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(default=utcnow_iso)

    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.id",
    )


class Message(Base):
    """会话中的一条消息。

    ``citations`` 与 ``context_chunks`` 以 JSON 文本保存：
    - 用户消息的 ``context_chunks``：回答该问题时提供给模型的代码块 id
    - 助手消息的 ``citations``：``[{label, chunk_id, rel_path, start_line, end_line, name}]``
    """

    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    # user / assistant
    role: Mapped[str]
    content: Mapped[str]
    # 回答这条消息时实际使用的检索模式
    retrieval_mode: Mapped[str | None]
    citations: Mapped[str | None]
    context_chunks: Mapped[str | None]
    prompt_tokens: Mapped[int | None]
    completion_tokens: Mapped[int | None]
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class AgentRun(Base):
    """一次 Agent 任务。``status`` 的取值见 ``agent/states.py``。"""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    task: Mapped[str]
    status: Mapped[str]
    # 已记录的步骤数，与 agent_steps 的行数一致；列表接口不必 count
    step_count: Mapped[int] = mapped_column(default=0)
    final_answer: Mapped[str | None]
    # 失败原因，JSON：``{"code": "...", "message": "..."}``。非失败状态为空
    error: Mapped[str | None]
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)
    started_at: Mapped[str | None]
    finished_at: Mapped[str | None]

    steps: Mapped[list[AgentStep]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="AgentStep.seq",
    )


class AgentStep(Base):
    """执行轨迹中的一步：一次模型调用或一次工具调用。

    ``state`` 是记录该步时任务所处的状态（PLANNING / REASONING / TOOL_EXECUTING / FINALIZING）。
    模型调用步骤的 ``result`` 是模型响应的摘要；工具调用步骤的 ``arguments`` 是校验后的参数，
    ``result`` 是工具结果（JSON 文本，超过上限时已截断）。
    """

    __tablename__ = "agent_steps"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_agent_steps_run_seq"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    seq: Mapped[int]
    state: Mapped[str]
    tool_name: Mapped[str | None]
    arguments: Mapped[str | None]  # JSON
    result: Mapped[str | None]
    truncated: Mapped[bool] = mapped_column(default=False)
    duration_ms: Mapped[int]
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)

    run: Mapped[AgentRun] = relationship(back_populates="steps")


class ChangeSet(Base):
    """一组等待用户确认的文件修改（修改计划 + 逐文件 Diff）。

    ``status``：``pending`` → ``applied`` → ``rolled_back``；``pending`` → ``rejected``；
    应用过程中写文件失败则为 ``failed``（已写入的文件会尝试从备份恢复，逐文件结果见 ``error``）。
    ``confirm_token`` 在创建时随机生成，应用时必须原样带回，用来把确认绑定到用户看到的那一版 Diff。
    ``error`` 保存 JSON：
    ``{"code", "message", "files": [{"path", "status", "error"?}], "summary"}``。
    """

    __tablename__ = "change_sets"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    # 来源任务；任务被删除时置空，变更集本身保留
    run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    title: Mapped[str]
    plan: Mapped[str]
    status: Mapped[str]
    confirm_token: Mapped[str] = mapped_column(String(64))
    # 应用时的备份目录（绝对路径），未应用时为空
    backup_dir: Mapped[str | None]
    error: Mapped[str | None]  # JSON
    created_at: Mapped[str] = mapped_column(default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(default=utcnow_iso)
    applied_at: Mapped[str | None]

    files: Mapped[list[ChangeFile]] = relationship(
        back_populates="change_set",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="ChangeFile.id",
    )


class ChangeFile(Base):
    """变更集中的一个文件。

    ``old_hash`` 是生成 Diff 时文件内容的哈希，应用前比对，文件此后有变化则拒绝覆盖；
    ``new_hash`` 是将要写入的内容的哈希，写后校验。``old_content`` / ``new_content``
    供界面展示 before/after；``encoding`` 记录写回时使用的编码
    （``utf-8`` 或带 BOM 的 ``utf-8-sig``）。
    """

    __tablename__ = "change_files"
    __table_args__ = (
        UniqueConstraint("change_set_id", "rel_path", name="uq_change_files_set_path"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    change_set_id: Mapped[int] = mapped_column(ForeignKey("change_sets.id", ondelete="CASCADE"))
    rel_path: Mapped[str]
    old_hash: Mapped[str] = mapped_column(String(64))
    new_hash: Mapped[str] = mapped_column(String(64))
    diff_text: Mapped[str]
    old_content: Mapped[str]
    new_content: Mapped[str]
    encoding: Mapped[str]
    # 应用后备份文件的绝对路径；未应用时为空
    backup_path: Mapped[str | None]

    change_set: Mapped[ChangeSet] = relationship(back_populates="files")
