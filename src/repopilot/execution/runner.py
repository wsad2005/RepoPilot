"""白名单命令执行器：Agent 唯一可以启动子进程的入口。

原则（见 SECURITY_DESIGN.md 第 4 节）：
- 永远不用 shell。命令以参数列表传给 ``subprocess.run``，模型提供的任何字符串都是一个独立的参数，
  不可能被解释成多条命令。
- 模型只能提供“受约束的字段”（路径、白名单内的开关、长度受限的 pytest 关键字表达式），
  由本模块映射为固定的参数列表；其余部分（解释器、子命令、禁用缓存的开关）由执行器决定。
- 以 ``sys.executable -m <module>`` 运行，使用当前虚拟环境的解释器，不受 PATH 劫持影响。
- 固定附加禁用缓存的参数并禁止写入字节码：这只避免工具自身在仓库中产生附带文件，
  **不保证 pytest 不修改仓库**——pytest 会执行项目代码，调用方必须先检查项目的信任开关。
- 输出按字节截断；超时后子进程被终止，并作为结果返回而不是抛出异常。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from repopilot.core.text import truncate_utf8
from repopilot.exceptions import InvalidToolArgumentsError, ToolError

# 单个输出流（stdout / stderr）允许的最大字节数
MAX_OUTPUT_BYTES = 20_000
# ``pytest -k`` 表达式的最大长度
KEYWORD_MAX_CHARS = 100
_TRUNCATION_MARK = "\n...[输出已截断]"


@dataclass(frozen=True)
class CommandSpec:
    """一种允许执行的命令及其约束。"""

    name: str
    # 以 ``python -m <module>`` 的方式运行
    module: str
    subcommand: str | None = None
    # 执行器固定附加的参数，不由模型控制
    fixed_args: tuple[str, ...] = ()
    # 模型可以附加的参数：只有在这个集合内的才会被接受
    allowed_flags: frozenset[str] = frozenset()
    # 单次执行的最长等待秒数
    max_timeout_seconds: float = 60


SPECS: dict[str, CommandSpec] = {
    "pytest": CommandSpec(
        name="pytest",
        module="pytest",
        # 禁用缓存插件，避免 pytest 自身在仓库根目录写 .pytest_cache。
        # 这只消除工具附带的写入，不保证 pytest 不修改仓库：pytest 会执行项目代码，
        # 真正的控制是项目级的信任开关（trust_code_execution）
        fixed_args=("-p", "no:cacheprovider"),
        allowed_flags=frozenset({"-q", "-v", "-x", "-s", "--tb=short", "--tb=line"}),
        max_timeout_seconds=120,
    ),
    "ruff": CommandSpec(
        name="ruff",
        module="ruff",
        subcommand="check",
        # --no-cache：ruff 默认会在仓库根目录写 .ruff_cache
        fixed_args=("--no-cache",),
        allowed_flags=frozenset({"-q", "--statistics"}),
        max_timeout_seconds=60,
    ),
}


@dataclass(frozen=True)
class CommandResult:
    """一次命令执行的结果。``returncode`` 在超时时为 None。"""

    returncode: int | None
    stdout: str
    stderr: str
    duration_ms: int
    truncated: bool
    timed_out: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
            "timed_out": self.timed_out,
        }


def build_command(
    spec: CommandSpec,
    *,
    paths: Sequence[str] = (),
    flags: Sequence[str] = (),
    keyword: str | None = None,
) -> list[str]:
    """把受约束的字段映射为固定的参数列表。任何不在白名单内的参数都会被拒绝。

    ``keyword`` 是 ``pytest -k <表达式>`` 的表达式，作为单独的字段处理，长度受限。
    """
    unknown = [flag for flag in flags if flag not in spec.allowed_flags]
    if unknown:
        raise InvalidToolArgumentsError(
            f"参数不在允许范围内: {', '.join(unknown)}",
            details={"allowed": sorted(spec.allowed_flags)},
        )
    if keyword is not None and (
        not keyword.strip() or len(keyword) > KEYWORD_MAX_CHARS or "\x00" in keyword
    ):
        raise InvalidToolArgumentsError(
            f"keyword 必须是 1 到 {KEYWORD_MAX_CHARS} 个字符的表达式",
            details={"max_chars": KEYWORD_MAX_CHARS},
        )
    argv = [sys.executable, "-m", spec.module]
    if spec.subcommand:
        argv.append(spec.subcommand)
    argv.extend(spec.fixed_args)
    argv.extend(paths)
    argv.extend(flags)
    if keyword is not None:
        # 表达式作为独立的参数传入，没有 shell，不会被拆分或解释
        argv.extend(["-k", keyword])
    return argv


def child_environment(overrides: Mapping[str, str] | None = None) -> dict[str, str]:
    """子进程的环境变量：继承当前环境，并加上两项固定设置。"""
    env = dict(os.environ)
    # 子进程按 UTF-8 输出。Windows 下管道输出默认按本地代码页（如 GBK）编码，会导致乱码
    env.setdefault("PYTHONUTF8", "1")
    # 不让被检查的仓库因为导入模块而生成 __pycache__
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    if overrides:
        env.update(overrides)
    return env


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
    env_overrides: Mapping[str, str] | None = None,
) -> CommandResult:
    """执行一个参数列表形式的命令。

    ``shell`` 固定为 False；``cwd`` 由调用方固定为仓库根目录；超时后子进程被终止，
    结果中 ``timed_out`` 为 True、``returncode`` 为 None。
    """
    if timeout <= 0:
        raise ValueError("timeout 必须大于 0")
    options: dict[str, object] = {}
    if os.name == "nt":
        # 不为子进程弹出控制台窗口
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    started = time.monotonic()
    timed_out = False
    try:
        # argv 由白名单构造、没有 shell，这里不存在命令注入面
        completed = subprocess.run(
            list(argv),
            cwd=str(cwd),
            shell=False,
            capture_output=True,
            timeout=timeout,
            env=child_environment(env_overrides),
            check=False,
            **options,
        )
        returncode: int | None = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = None
        # subprocess.run 在超时后会终止子进程；Windows 上异常带有已捕获的输出，POSIX 上没有
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
    duration_ms = int((time.monotonic() - started) * 1000)
    out_text, out_truncated = _truncate(stdout, max_output_bytes)
    err_text, err_truncated = _truncate(stderr, max_output_bytes)
    return CommandResult(
        returncode=returncode,
        stdout=out_text,
        stderr=err_text,
        duration_ms=duration_ms,
        truncated=out_truncated or err_truncated,
        timed_out=timed_out,
    )


def run_git(
    args: Sequence[str], *, cwd: Path, timeout: float, max_output_bytes: int = MAX_OUTPUT_BYTES
) -> CommandResult:
    """执行只读的 git 命令。``args`` 由调用方固定给出，不包含模型提供的原始字符串。"""
    git = shutil.which("git")
    if git is None:
        raise ToolError("未找到 git 命令，无法读取 Git 差异", details={"code": "git_not_available"})
    # GIT_OPTIONAL_LOCKS=0：git diff 默认可能顺手刷新索引文件，这里明确禁止它写 .git/index
    return run_command(
        [git, "-C", str(cwd), *args],
        cwd=cwd,
        timeout=timeout,
        max_output_bytes=max_output_bytes,
        env_overrides={"GIT_OPTIONAL_LOCKS": "0"},
    )


def _truncate(data: bytes, max_bytes: int) -> tuple[str, bool]:
    """把输出流截断到 ``max_bytes`` 字节以内。无法解码的字节显示为替换字符，不会抛出异常。"""
    return truncate_utf8(data.decode("utf-8", errors="replace"), max_bytes, _TRUNCATION_MARK)
