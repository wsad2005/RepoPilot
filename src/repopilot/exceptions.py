"""统一异常体系。

约定：
- 每个异常带稳定的 ``code``（供前端与调用方判断）和 ``http_status``（供 API 层统一转换）。
- 业务代码只抛出 RepoPilotError 的子类；API 层的异常处理器负责转成 JSON 响应。
"""

from __future__ import annotations

from typing import Any


class RepoPilotError(Exception):
    """所有业务异常的基类。"""

    code = "internal_error"
    http_status = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}


# ---------- 输入与资源 ----------


class InvalidArgumentError(RepoPilotError):
    """调用方传入了不合法的参数。"""

    code = "invalid_argument"
    http_status = 400


class NotFoundError(RepoPilotError):
    """请求的资源不存在。"""

    code = "not_found"
    http_status = 404


class ConflictError(RepoPilotError):
    """与现有状态冲突，例如重复导入同一目录。"""

    code = "conflict"
    http_status = 409


class PathSecurityError(RepoPilotError):
    """路径试图越出仓库根目录，或包含不允许的成分。"""

    code = "path_not_allowed"
    http_status = 403


class ConfigError(RepoPilotError):
    """配置缺失或不合法，例如未配置大模型密钥却调用了问答功能。"""

    code = "configuration_error"
    http_status = 400


# ---------- 索引与存储 ----------


class IndexingError(RepoPilotError):
    """索引过程失败。"""

    code = "indexing_failed"


class TooManyFilesError(IndexingError):
    """仓库文件数量超过上限。"""

    code = "too_many_files"
    http_status = 413


class StorageError(RepoPilotError):
    """数据库操作失败。"""

    code = "storage_error"


# ---------- 检索与模型 ----------


class RetrievalError(RepoPilotError):
    """检索失败。"""

    code = "retrieval_failed"


class QuerySyntaxError(RetrievalError):
    """检索表达式无法解析。"""

    code = "query_syntax_error"
    http_status = 400


class VectorStoreError(RetrievalError):
    """向量库操作失败，或 ChromaDB 不可用。"""

    code = "vector_store_error"


class LLMError(RepoPilotError):
    """调用 OpenAI 兼容接口失败。

    子类按“调用方该如何应对”划分，``retryable`` 标明重试是否有意义。
    ``details`` 里带有 HTTP 状态码、第几次尝试与服务端返回的错误信息，不含请求头和密钥。
    """

    code = "llm_error"
    http_status = 502
    retryable = False


class LLMNotConfiguredError(LLMError):
    """未配置大模型密钥或地址。"""

    code = "llm_not_configured"
    http_status = 400


class LLMAuthError(LLMError):
    """服务端拒绝了密钥（401 / 403）。重试没有意义，需要用户检查配置。"""

    code = "llm_auth_error"


class LLMRateLimitError(LLMError):
    """触发限流或配额不足（429）。稍后重试可能成功。"""

    code = "llm_rate_limited"
    http_status = 503
    retryable = True


class LLMTimeoutError(LLMError):
    """请求超时。"""

    code = "llm_timeout"
    http_status = 504
    retryable = True


class LLMConnectionError(LLMError):
    """无法连接到服务端（网络不通、地址错误、连接被重置）。"""

    code = "llm_connection_error"
    retryable = True


class LLMServerError(LLMError):
    """服务端自身出错（5xx）。"""

    code = "llm_server_error"
    retryable = True


class LLMRequestError(LLMError):
    """服务端认为请求本身不合法（模型名不存在、参数不支持等）。"""

    code = "llm_request_error"


class LLMContextLengthError(LLMRequestError):
    """输入超过模型的上下文长度上限。需要减少上下文，而不是重试。"""

    code = "llm_context_length_exceeded"


class LLMResponseError(LLMError):
    """服务端返回了 200，但响应内容不是预期的结构。"""

    code = "llm_invalid_response"


# ---------- Agent 与代码修改（阶段 3、4 起使用） ----------


class ToolError(RepoPilotError):
    """Agent 工具调用失败。

    工具错误不会让任务崩溃：运行器把 ``code`` 与 ``message`` 作为工具结果回传给模型，
    模型可以据此改用其他工具或修正参数。
    """

    code = "tool_error"
    http_status = 400


class UnknownToolError(ToolError):
    """模型请求了未注册的工具。"""

    code = "unknown_tool"


class InvalidToolArgumentsError(ToolError):
    """工具参数不是合法 JSON，或不符合该工具的参数 Schema。"""

    code = "invalid_tool_arguments"


class ToolPermissionDeniedError(ToolError):
    """工具所需的权限未开启，例如项目未受信任时尝试运行 pytest。"""

    code = "tool_permission_denied"


class EditError(RepoPilotError):
    """代码修改流程失败（Diff 过期、确认令牌错误等）。"""

    code = "edit_error"
    http_status = 400


class InvalidConfirmTokenError(EditError):
    """应用变更集时未提供或提供了错误的确认令牌。"""

    code = "invalid_confirm_token"


class StaleChangesetError(EditError):
    """文件在生成 Diff 之后发生了变化，拒绝覆盖；需要重新生成变更集。"""

    code = "stale_changeset"
    http_status = 409


class DirtyWorktreeError(EditError):
    """工作区有未提交的改动，应用前需要用户额外确认。"""

    code = "dirty_worktree"
    http_status = 409


class ChangeSetStateError(EditError):
    """变更集当前状态不允许该操作（例如重复应用、对未应用的变更集恢复）。"""

    code = "changeset_state_conflict"
    http_status = 409


class BackupFailedError(EditError):
    """应用前备份失败，没有写入任何文件。"""

    code = "backup_failed"
    http_status = 500


class ApplyFailedError(EditError):
    """应用过程中写入失败。``details.files`` 逐文件说明哪些已恢复、哪些未变更、哪些需要手工处理。"""

    code = "apply_failed"
    http_status = 500


class RollbackFailedError(EditError):
    """恢复过程中有文件恢复失败。``details.files`` 逐文件说明结果。"""

    code = "rollback_failed"
    http_status = 500
