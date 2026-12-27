"""工具执行时共享的上下文。

工具不直接操作数据库：需要查询代码库时通过 ``project_service`` / ``search_service``，
由运行器为每次工具调用提供一个事务会话。``root`` 是已经规范化的仓库根目录，
所有涉及文件路径的工具都必须以它为基准调用 ``core.paths`` 中的校验函数。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from repopilot.config import Settings
from repopilot.services.project_service import ProjectService
from repopilot.services.search_service import SearchService


@dataclass
class ToolContext:
    project_id: int
    project_name: str
    root: Path
    settings: Settings
    project_service: ProjectService
    search_service: SearchService
    # 整个任务的截止时刻（``time.monotonic()`` 读数）。工具启动子进程时据此缩短超时
    deadline: float | None = None

    def remaining_seconds(self) -> float | None:
        if self.deadline is None:
            return None
        return max(self.deadline - time.monotonic(), 0.0)
