"""Git 工作区状态（只读）。

只执行固定参数的 ``git status --porcelain -z``。用 ``-z`` 分隔是为了让含空格或非 ASCII 的路径
不被 git 加引号转义，解析更可靠；``GIT_OPTIONAL_LOCKS=0``（由 run_git 设置）避免顺手刷新索引。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from repopilot.exceptions import ToolError
from repopilot.execution.runner import run_git

GIT_STATUS_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class GitStatus:
    """``is_repo`` 为 False 时 ``clean`` 恒为 True（没有仓库就没有“未提交改动”这个概念）。"""

    is_repo: bool
    clean: bool
    dirty_paths: tuple[str, ...]
    # git 不可用或超时时的说明；非 Git 仓库时为空
    error: str | None = None


def parse_porcelain_z(output: str) -> list[str]:
    """解析 ``git status --porcelain -z`` 的输出，返回有改动的路径（重命名取新路径）。"""
    entries = [entry for entry in output.split("\0") if entry]
    paths: list[str] = []
    skip_next = False
    for entry in entries:
        if skip_next:
            # 上一条是重命名 / 复制，这一条是它的原路径
            skip_next = False
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            skip_next = True
        if path:
            paths.append(path)
    return paths


def read_git_status(root: Path) -> GitStatus:
    if not root.is_dir():
        return GitStatus(False, True, (), error=f"目录不存在: {root}")
    try:
        result = run_git(
            ["status", "--porcelain", "-z"],
            cwd=root,
            timeout=GIT_STATUS_TIMEOUT_SECONDS,
            max_output_bytes=1_000_000,
        )
    except ToolError as exc:
        return GitStatus(False, True, (), error=exc.message)
    if result.timed_out:
        return GitStatus(False, True, (), error="git status 超时")
    if result.returncode != 0:
        # 128：不在 Git 仓库中
        return GitStatus(False, True, ())
    paths = parse_porcelain_z(result.stdout)
    return GitStatus(True, not paths, tuple(paths))
