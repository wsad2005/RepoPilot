"""命令执行器测试：白名单、参数映射、超时、输出截断、子进程环境。

超时与截断测试会启动真实的子进程，但只运行 ``python -c`` 的几行代码，不依赖任何仓库。
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from repopilot.exceptions import InvalidToolArgumentsError, ToolError
from repopilot.execution.runner import (
    KEYWORD_MAX_CHARS,
    SPECS,
    build_command,
    child_environment,
    run_command,
    run_git,
)

PY = sys.executable


# ---------- 参数白名单 ----------


def test_pytest_command_has_fixed_shape_and_only_whitelisted_flags():
    argv = build_command(SPECS["pytest"], paths=["tests/test_a.py"], flags=["-q", "-x"])
    assert argv == [
        PY,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",  # 固定参数：不让 pytest 往被测仓库写缓存目录
        "tests/test_a.py",
        "-q",
        "-x",
    ]


def test_pytest_keyword_is_passed_as_one_argument():
    argv = build_command(SPECS["pytest"], keyword="login and not slow")
    assert argv[-2:] == ["-k", "login and not slow"]


@pytest.mark.parametrize(
    "flag",
    ["--cache-clear", "--fix", "-k", "--rootdir=/", "; rm -rf .", "$(whoami)", "--basetemp=x"],
)
def test_pytest_rejects_any_flag_outside_the_whitelist(flag):
    with pytest.raises(InvalidToolArgumentsError) as info:
        build_command(SPECS["pytest"], flags=[flag])
    assert info.value.code == "invalid_tool_arguments"
    assert info.value.details["allowed"] == sorted(SPECS["pytest"].allowed_flags)


@pytest.mark.parametrize("keyword", ["", "   ", "x" * (KEYWORD_MAX_CHARS + 1), "a\x00b"])
def test_pytest_rejects_invalid_keyword_expressions(keyword):
    with pytest.raises(InvalidToolArgumentsError):
        build_command(SPECS["pytest"], keyword=keyword)


def test_ruff_check_never_writes_files():
    argv = build_command(SPECS["ruff"], paths=["src"], flags=["--statistics"])
    assert argv == [PY, "-m", "ruff", "check", "--no-cache", "src", "--statistics"]
    for forbidden in ("--fix", "--fix-only", "--unsafe-fixes", "--watch"):
        with pytest.raises(InvalidToolArgumentsError):
            build_command(SPECS["ruff"], flags=[forbidden])


def test_unknown_spec_cannot_be_looked_up():
    assert SPECS.keys() == {"pytest", "ruff"}  # 白名单里只有这两种命令


# ---------- 子进程环境与调用方式 ----------


def test_child_environment_forces_utf8_and_no_bytecode(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    env = child_environment({"GIT_OPTIONAL_LOCKS": "0"})
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert env["GIT_OPTIONAL_LOCKS"] == "0"
    # 用户显式设置的值不会被覆盖
    assert child_environment({"PYTHONUTF8": "0"})["PYTHONUTF8"] == "0"


def test_run_command_never_uses_a_shell(monkeypatch: pytest.MonkeyPatch, tmp_path):
    captured: dict = {}

    class _Completed:
        returncode = 0
        stdout = b""
        stderr = b""

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _Completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    run_command([PY, "-c", "pass"], cwd=tmp_path, timeout=5)
    kwargs = captured["kwargs"]
    assert kwargs["shell"] is False
    assert kwargs["capture_output"] is True and kwargs["check"] is False
    assert kwargs["cwd"] == str(tmp_path) and kwargs["timeout"] == 5
    assert kwargs["env"]["PYTHONUTF8"] == "1"
    if os.name == "nt":
        assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_run_command_rejects_non_positive_timeout(tmp_path):
    with pytest.raises(ValueError):
        run_command([PY, "-c", "pass"], cwd=tmp_path, timeout=0)


# ---------- 真实子进程 ----------


def test_run_command_captures_output_and_runs_in_cwd(tmp_path):
    (tmp_path / "sub").mkdir()
    result = run_command(
        [
            PY,
            "-c",
            "import os, sys; print(os.getcwd()); print(sys.stdout.encoding, file=sys.stderr)",
        ],
        cwd=tmp_path / "sub",
        timeout=30,
    )
    assert result.returncode == 0
    assert os.path.normcase(result.stdout.strip()) == os.path.normcase(str(tmp_path / "sub"))
    # 管道输出按 UTF-8 编码，而不是本地代码页
    assert result.stderr.strip().lower() == "utf-8"
    assert not result.truncated and not result.timed_out
    assert result.to_dict()["returncode"] == 0


def test_run_command_reports_nonzero_exit_code_and_stderr(tmp_path):
    result = run_command([PY, "-c", "import sys; sys.exit(3)"], cwd=tmp_path, timeout=30)
    assert result.returncode == 3 and not result.timed_out


def test_timeout_kills_the_process_and_is_reported_not_raised(tmp_path):
    result = run_command([PY, "-c", "import time; time.sleep(30)"], cwd=tmp_path, timeout=0.5)
    assert result.timed_out is True
    assert result.returncode is None
    assert result.duration_ms < 10_000  # 没有等子进程自然结束


def test_output_is_truncated_by_bytes(tmp_path):
    result = run_command(
        [PY, "-c", "print('x' * 100_000)"], cwd=tmp_path, timeout=30, max_output_bytes=1_000
    )
    assert result.truncated is True
    assert len(result.stdout.encode("utf-8")) < 1_100
    assert "输出已截断" in result.stdout


def test_multibyte_output_survives_truncation(tmp_path):
    result = run_command(
        [PY, "-c", "print('中' * 10_000)"], cwd=tmp_path, timeout=30, max_output_bytes=1_000
    )
    assert result.truncated is True
    assert len(result.stdout.encode("utf-8")) <= 1_000
    assert result.stdout.startswith("中中中")


# ---------- git ----------


def test_git_diff_in_a_non_repository_reports_failure_instead_of_raising(tmp_path):
    result = run_git(["diff"], cwd=tmp_path, timeout=30)
    assert result.returncode != 0
    assert "not a git repository" in result.stderr.lower()


def test_missing_git_is_a_tool_error(monkeypatch: pytest.MonkeyPatch):
    import repopilot.execution.runner as runner

    monkeypatch.setattr(runner.shutil, "which", lambda _name: None)
    with pytest.raises(ToolError) as info:
        run_git(["diff"], cwd=".", timeout=1)
    assert info.value.details == {"code": "git_not_available"}
