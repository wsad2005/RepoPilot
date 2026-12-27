"""Agent 任务的状态。

状态流转（ARCHITECTURE.md 8.1）::

    PENDING → PLANNING → REASONING ⇄ TOOL_EXECUTING → FINALIZING → DONE
                        │              │
                        └──────────────┴→ FAILED | TIMEOUT | CANCELLED | MAX_STEPS

状态以字符串形式存入 ``agent_runs.status`` 并原样返回给前端。
"""

from __future__ import annotations

from enum import StrEnum


class AgentState(StrEnum):
    PENDING = "pending"
    PLANNING = "planning"
    REASONING = "reasoning"
    TOOL_EXECUTING = "tool_executing"
    FINALIZING = "finalizing"
    DONE = "done"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    MAX_STEPS = "max_steps"


# 任务仍在进行中（尚未得出结论）的状态。服务重启后这些状态的任务无法继续，会被标记为失败
ACTIVE_STATES = frozenset(
    {
        AgentState.PENDING,
        AgentState.PLANNING,
        AgentState.REASONING,
        AgentState.TOOL_EXECUTING,
        AgentState.FINALIZING,
    }
)
# 终止状态：不再变化，也不能再取消
TERMINAL_STATES = frozenset(
    {
        AgentState.DONE,
        AgentState.FAILED,
        AgentState.TIMEOUT,
        AgentState.CANCELLED,
        AgentState.MAX_STEPS,
    }
)

# 任务失败原因的稳定代码，存放在 ``agent_runs.error`` 的 ``code`` 字段中。
# 模型服务错误直接使用 LLMError 的 code（如 llm_rate_limited），不在此重复定义
ERROR_TIMEOUT = "agent_timeout"
ERROR_MAX_STEPS = "max_steps"
ERROR_CONSECUTIVE_TOOL_FAILURES = "consecutive_tool_failures"
ERROR_INTERRUPTED = "interrupted"
ERROR_INTERNAL = "agent_internal_error"
