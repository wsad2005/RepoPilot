"""API 请求与响应模型。"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------- 请求 ----------


class ImportProjectRequest(BaseModel):
    root_path: str = Field(min_length=1, description="本地仓库目录的绝对路径")
    name: str | None = Field(default=None, max_length=200)
    # 运行 pytest 等同于执行仓库代码，默认关闭，只能由用户显式开启
    trust_code_execution: bool = False


class TrustRequest(BaseModel):
    trust_code_execution: bool


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int | None = Field(default=None, ge=1, le=50)
    # 不指定时使用配置的默认模式。指定 hybrid 但未配置 Embedding 时会退回 keyword 并给出警告
    mode: Literal["keyword", "hybrid"] | None = None


# ---------- 响应 ----------


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    root_path: str
    trust_code_execution: bool
    created_at: str
    updated_at: str
    last_indexed_at: str | None
    file_count: int
    chunk_count: int


class VectorSyncOut(BaseModel):
    """向量索引同步的结果。未启用混合检索时整个字段为 null。"""

    embedded: int
    removed: int
    unchanged: int
    error: str | None = None


class ImportProjectOut(ProjectOut):
    vector_sync: VectorSyncOut | None = None


class IndexStatsOut(BaseModel):
    added: int
    updated: int
    removed: int
    unchanged: int
    fallback_files: int
    skipped: dict[str, int]
    duration_ms: int


class ReindexOut(BaseModel):
    project: ProjectOut
    stats: IndexStatsOut
    vector_sync: VectorSyncOut | None = None


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rel_path: str
    suffix: str
    size_bytes: int
    content_hash: str
    parse_status: str
    indexed_at: str


class FileContentOut(BaseModel):
    rel_path: str
    content: str
    parse_status: str
    stale: bool  # 文件在索引之后被修改过，需要重新索引


class ChunkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    file_id: int
    lang: str
    kind: str
    name: str | None
    qualified_name: str | None
    start_line: int
    end_line: int
    content: str | None
    content_hash: str
    signature: str | None
    docstring: str | None
    parent: str | None
    rel_path: str


class ImportEdgeOut(BaseModel):
    id: int
    from_file: str
    line: int
    module: str
    level: int
    resolved_file: str | None


class SearchHitOut(BaseModel):
    chunk_id: int
    rel_path: str
    kind: str
    name: str | None
    qualified_name: str | None
    start_line: int
    end_line: int
    content: str
    docstring: str | None
    score: float
    sources: list[str]
    # 向量检索给出的余弦距离；未经过向量检索的结果为 null
    distance: float | None = None


class SearchWarningOut(BaseModel):
    """检索过程中的降级或异常说明。"""

    code: str
    message: str


class SearchResponse(BaseModel):
    # 实际使用的检索模式：keyword 或 hybrid。界面必须展示这个值，而不是用户请求的模式
    retrieval_mode: str
    requested_mode: str
    tokens: list[str]
    warnings: list[SearchWarningOut]
    results: list[SearchHitOut]


# ---------- 会话与问答 ----------


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    created_at: str
    updated_at: str


class ConversationWithCountOut(ConversationOut):
    message_count: int


class CitationOut(BaseModel):
    """回答中的一处代码引用，对应一个真实提供给模型的代码块。"""

    label: str
    chunk_id: int
    rel_path: str
    start_line: int
    end_line: int
    name: str | None


def _from_json(value: object) -> object:
    if isinstance(value, str):
        return json.loads(value)
    return value


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: str
    content: str
    retrieval_mode: str | None
    citations: list[CitationOut] = Field(default_factory=list)
    # 仅用户消息有值：回答该问题时提供给模型的代码块 id
    context_chunks: list[int] = Field(default_factory=list)
    created_at: str

    @field_validator("citations", "context_chunks", mode="before")
    @classmethod
    def _parse_json(cls, value: object) -> object:
        # 用户消息没有引用、助手消息没有上下文列表：数据库中为空值，对外返回空列表
        return _from_json(value) if value is not None else []


class AskRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)

    @field_validator("content")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        # 只含空白的提问没有意义，不应浪费一次检索与模型调用
        if not value.strip():
            raise ValueError("问题内容不能为空白")
        return value


class AskResponse(BaseModel):
    answer: str
    citations: list[CitationOut]
    # 实际使用的检索模式；没有配置 Embedding 时为 keyword
    retrieval_mode: str
    context_chunks: list[int]
    warnings: list[SearchWarningOut]
    prompt_tokens: int | None
    completion_tokens: int | None


# ---------- Agent 研发任务 ----------


class AgentRunRequest(BaseModel):
    task: str = Field(min_length=1, max_length=8000, description="研发任务或问题描述")

    @field_validator("task")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("任务内容不能为空白")
        return value


class AgentErrorOut(BaseModel):
    """任务失败的原因：稳定的代码与给人看的说明。"""

    code: str
    message: str


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    task: str
    # pending / planning / reasoning / tool_executing / finalizing /
    # done / failed / timeout / cancelled / max_steps
    status: str
    step_count: int
    final_answer: str | None
    error: AgentErrorOut | None
    created_at: str
    started_at: str | None
    finished_at: str | None

    @field_validator("error", mode="before")
    @classmethod
    def _parse_error(cls, value: object) -> object:
        return _from_json(value) if value is not None else None


class AgentStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    seq: int
    # planning / reasoning / tool_executing / finalizing
    state: str
    tool_name: str | None
    # 工具调用时为校验后的参数（无法解析时为 {"_raw": 原始字符串}）；模型调用时为 null
    arguments: dict[str, Any] | None
    # 模型调用的响应摘要或工具结果（JSON 文本，超过上限时已截断）
    result: str | None
    truncated: bool
    duration_ms: int
    created_at: str

    @field_validator("arguments", mode="before")
    @classmethod
    def _parse_arguments(cls, value: object) -> object:
        return _from_json(value) if value is not None else None


class AgentStepPageOut(BaseModel):
    """增量拉取的一页步骤。``next_after`` 作为下一次 ``after`` 参数。"""

    steps: list[AgentStepOut]
    next_after: int


# ---------- 变更集（代码修改） ----------


class EditIn(BaseModel):
    """一处精确替换：原文必须在文件中恰好出现一次。"""

    old_text: str = Field(min_length=1, max_length=100_000)
    new_text: str = Field(max_length=100_000)


class ChangeSpecIn(BaseModel):
    """对一个文件的修改：``edits``（精确替换）与 ``new_content``（整文件内容）二选一。"""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500, description="相对仓库根目录的已索引文件")
    edits: list[EditIn] | None = Field(default=None, min_length=1, max_length=50)
    new_content: str | None = Field(default=None, max_length=1_000_000)

    @model_validator(mode="after")
    def _exactly_one_mode(self) -> ChangeSpecIn:
        if (self.edits is None) == (self.new_content is None):
            raise ValueError("必须且只能提供 edits 或 new_content 之一")
        return self


class CreateChangesetRequest(BaseModel):
    """手动提出修改。``run_id`` 把变更集关联到产生它的 Agent 任务（可选）。"""

    # 未知字段直接拒绝，避免调用方以为某个字段生效了而实际被忽略
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    plan: str = Field(min_length=1, max_length=20_000, description="修改计划：为什么改、改什么")
    changes: list[ChangeSpecIn] = Field(min_length=1, max_length=20)
    run_id: int | None = Field(
        default=None, description="关联的 Agent 任务 id，必须是同一个项目的任务"
    )

    @field_validator("plan")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("修改计划不能为空白")
        return value


class ApplyChangesetRequest(BaseModel):
    # 创建变更集时生成、随详情一起返回；应用时原样带回，确认因此绑定到用户看到的那一版 Diff
    confirm_token: str = Field(min_length=1, max_length=200)
    # 工作区有未提交改动时必须显式勾选
    confirm_dirty_worktree: bool = False


class ChangeFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    rel_path: str
    old_hash: str
    new_hash: str
    diff_text: str
    old_content: str
    new_content: str
    additions: int = 0
    deletions: int = 0
    backup_path: str | None


class ChangeSetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    run_id: int | None
    title: str
    plan: str
    # pending / applied / rejected / rolled_back / failed
    status: str
    confirm_token: str
    # 失败或部分完成时的逐文件结果：
    # {code, message, files: [{path, status, error, backup_path}], summary}
    error: dict[str, Any] | None
    backup_dir: str | None
    created_at: str
    updated_at: str
    applied_at: str | None
    files: list[ChangeFileOut] = Field(default_factory=list)

    @field_validator("error", mode="before")
    @classmethod
    def _parse_error(cls, value: object) -> object:
        return _from_json(value) if value is not None else None


class GitStatusOut(BaseModel):
    """工作区状态。``is_repo`` 为 false 时 ``clean`` 恒为 true。"""

    is_repo: bool
    clean: bool
    dirty_paths: list[str]
    error: str | None = None


class HealthOut(BaseModel):
    status: str
    version: str
    schema_version: int
    retrieval_mode: str


class ConfigOut(BaseModel):
    """对外公开的配置。密钥只返回是否存在以及脱敏后的末 4 位。"""

    retrieval_mode: str
    llm_configured: bool
    llm_base_url: str | None
    llm_model: str | None
    llm_api_key_masked: str | None
    embedding_configured: bool
    embedding_base_url: str | None
    embedding_model: str | None
    embedding_api_key_masked: str | None
    data_dir: str
