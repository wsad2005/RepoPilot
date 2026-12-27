"""路径安全测试。重点：恶意路径必须被拒绝，合法路径必须可用。"""

import os
import sys

import pytest

from repopilot.core.paths import (
    is_within,
    module_name_from_relpath,
    resolve_inside,
    resolve_root,
    to_relpath,
)
from repopilot.exceptions import InvalidArgumentError, NotFoundError, PathSecurityError


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("x = 1", encoding="utf-8")
    (tmp_path / "README.md").write_text("# hi", encoding="utf-8")
    (tmp_path / "external.txt").write_text("outside", encoding="utf-8")
    return resolve_root(tmp_path)


def _rejected(root, candidate):
    with pytest.raises(PathSecurityError):
        resolve_inside(root, candidate, must_exist=False)


def test_valid_relative_paths(repo):
    assert resolve_inside(repo, "pkg/mod.py") == repo / "pkg" / "mod.py"
    assert resolve_inside(repo, "pkg\\mod.py") == repo / "pkg" / "mod.py"
    assert resolve_inside(repo, "./README.md") == repo / "README.md"
    assert to_relpath(repo / "pkg" / "mod.py", repo) == "pkg/mod.py"


def test_parent_traversal_is_rejected_even_when_target_is_inside(repo):
    # pkg/../README.md 实际在仓库内，但 .. 一律拒绝，规则简单且无法绕过
    _rejected(repo, "pkg/../README.md")
    _rejected(repo, "..")
    _rejected(repo, "pkg/..\\..\\secret.txt")


def test_absolute_drive_and_unc_paths_are_rejected(repo):
    for bad in (
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "C:/Windows/win.ini",
        "\\\\server\\share\\f",
        "//server/share/f",
        "\\\\?\\C:\\x",
        "\\\\README.md",
    ):
        _rejected(repo, bad)


def test_ntfs_streams_and_device_names_are_rejected(repo):
    _rejected(repo, "pkg/mod.py:hidden")
    _rejected(repo, "NUL")
    _rejected(repo, "pkg/con.txt")
    _rejected(repo, "aux.py")
    _rejected(repo, "pkg\x00mod.py")
    _rejected(repo, "")


def test_missing_and_non_regular_targets(repo):
    with pytest.raises(NotFoundError):
        resolve_inside(repo, "nope.py")
    with pytest.raises(InvalidArgumentError):
        resolve_inside(repo, "pkg")  # 目录不是常规文件
    # 不要求存在时，合法的新路径可以被解析（供写入前校验使用）
    assert resolve_inside(repo, "pkg/new.py", must_exist=False) == repo / "pkg" / "new.py"


@pytest.mark.skipif(sys.platform != "win32", reason="junction 仅 Windows")
def test_junction_to_outside_is_rejected(repo, tmp_path):
    import _winapi

    outside = tmp_path.parent / f"rp_outside_{os.getpid()}"
    outside.mkdir(exist_ok=True)
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    try:
        _winapi.CreateJunction(str(outside), str(repo / "pkg" / "linked"))
        with pytest.raises(PathSecurityError):
            resolve_inside(repo, "pkg/linked/secret.txt")
        assert not is_within(repo, repo / "pkg" / "linked" / "secret.txt")
    finally:
        os.rmdir(repo / "pkg" / "linked")  # 只删除联接本身，不触碰目标目录


def test_symlink_to_outside_is_rejected(repo, tmp_path):
    link = repo / "link.py"
    try:
        link.symlink_to(tmp_path / "external.txt")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境无法创建符号链接: {exc}")
    try:
        with pytest.raises(PathSecurityError):
            resolve_inside(repo, "link.py")
    finally:
        link.unlink()


def test_case_insensitive_within_on_windows(repo):
    if sys.platform != "win32":
        pytest.skip("大小写不敏感是 Windows 行为")
    assert is_within(repo, repo / "PKG" / "MOD.py")


def test_resolve_root_rejects_missing_and_file(tmp_path):
    with pytest.raises(NotFoundError):
        resolve_root(tmp_path / "missing")
    f = tmp_path / "f.txt"
    f.write_text("x", encoding="utf-8")
    with pytest.raises(InvalidArgumentError):
        resolve_root(f)


@pytest.mark.parametrize(
    ("rel", "src_root", "expected"),
    [
        ("pkg/mod.py", None, "pkg.mod"),
        ("pkg/__init__.py", None, "pkg"),
        ("mod.py", None, "mod"),
        ("src/pkg/mod.py", "src", "pkg.mod"),
        ("src/pkg/mod.py", None, "src.pkg.mod"),
        ("src/mod.py", "src", "mod"),
    ],
)
def test_module_name_from_relpath(rel, src_root, expected):
    assert module_name_from_relpath(rel, src_root=src_root) == expected
