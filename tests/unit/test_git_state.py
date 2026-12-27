"""Git 工作区状态解析的单元测试（含真实 git 仓库）。"""

from __future__ import annotations

import subprocess

from repopilot.edit.git_state import GitStatus, parse_porcelain_z, read_git_status


def git(*args: str, cwd) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_parse_porcelain_z_handles_modification_untracked_and_rename():
    output = " M shop/auth.py\0?? notes.md\0R  new/name.py\0old/name.py\0A  added.py\0"
    assert parse_porcelain_z(output) == ["shop/auth.py", "notes.md", "new/name.py", "added.py"]
    assert parse_porcelain_z("") == []


def test_status_outside_a_repository_is_not_dirty(tmp_path):
    status = read_git_status(tmp_path)
    assert status == GitStatus(is_repo=False, clean=True, dirty_paths=())
    # 目录不存在时如实报告，不抛出异常
    missing = read_git_status(tmp_path / "missing")
    assert (missing.is_repo, missing.clean, missing.dirty_paths) == (False, True, ())
    assert "目录不存在" in missing.error


def test_clean_and_dirty_repositories(tmp_path):
    (tmp_path / "a.txt").write_text("1\n", encoding="utf-8")
    git("init", "-b", "main", cwd=tmp_path)
    git("add", "-A", cwd=tmp_path)
    git("-c", "commit.gpgsign=false", "commit", "-m", "init", cwd=tmp_path)
    assert read_git_status(tmp_path) == GitStatus(is_repo=True, clean=True, dirty_paths=())

    (tmp_path / "a.txt").write_text("2\n", encoding="utf-8")
    (tmp_path / "sub dir").mkdir()
    (tmp_path / "sub dir" / "含 空格.txt").write_text("x", encoding="utf-8")
    status = read_git_status(tmp_path)
    assert status.is_repo is True and status.clean is False
    # -z 输出不会被引号转义，含空格与非 ASCII 的路径原样保留
    # -z 输出不会被引号转义，含空格与非 ASCII 的路径原样保留；未跟踪的目录按 git 的写法带末尾斜杠
    assert sorted(status.dirty_paths) == ["a.txt", "sub dir/"]


def test_git_unavailable_is_reported_not_raised(tmp_path, monkeypatch):
    import repopilot.edit.git_state as git_state
    from repopilot.exceptions import ToolError

    def failing(*_a, **_k):
        raise ToolError("未找到 git 命令", details={"code": "git_not_available"})

    monkeypatch.setattr(git_state, "run_git", failing)
    status = read_git_status(tmp_path)
    # 没有 git 时视为“非仓库、干净”，但把原因如实带回去
    assert (status.is_repo, status.clean, status.error) == (False, True, "未找到 git 命令")
