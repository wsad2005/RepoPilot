"""路径安全：所有“仓库内文件路径”的校验都必须经过这里。

模型输出与用户输入都被视为不可信。校验分两步：
1. 语法检查（不接触文件系统）：拒绝绝对路径、UNC、盘符、``..``、NTFS 数据流、保留设备名、NUL。
2. 文件系统检查：逐级拒绝符号链接与目录联接（junction），最后确认规范化结果仍在根目录内。

仓库内部一律使用 POSIX 风格的相对路径（``pkg/mod.py``）作为规范形式。
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from repopilot.exceptions import InvalidArgumentError, NotFoundError, PathSecurityError

# Windows 保留设备名：这些名字不能作为普通文件创建，却可能被解释为设备
_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        "com1",
        "com2",
        "com3",
        "com4",
        "com5",
        "com6",
        "com7",
        "com8",
        "com9",
        "lpt1",
        "lpt2",
        "lpt3",
        "lpt4",
        "lpt5",
        "lpt6",
        "lpt7",
        "lpt8",
        "lpt9",
    }
)


def _is_link(path: Path) -> bool:
    """符号链接或 Windows 目录联接（junction）。isjunction 需 Python 3.12+。"""
    return os.path.islink(path) or os.path.isjunction(path)


def _norm(path: Path) -> str:
    # Windows 路径不区分大小写，比较前统一大小写与分隔符
    return os.path.normcase(os.path.normpath(str(path)))


def is_within(root: Path, path: Path) -> bool:
    """path 是否位于 root 目录内（含 root 自身）。

    内部先对两者做规范化（解析符号链接与 junction），调用方传入未规范化的路径也安全。
    """
    try:
        return os.path.commonpath([_norm(root.resolve()), _norm(path.resolve())]) == _norm(
            root.resolve()
        )
    except OSError, ValueError:  # 不同盘符，或路径无法解析
        return False


def resolve_root(root: str | Path) -> Path:
    """校验并规范化仓库根目录。根目录由用户显式选择，允许本身位于符号链接之后。"""
    try:
        resolved = Path(root).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise NotFoundError(f"仓库目录不存在或无法访问: {root}") from exc
    if not resolved.is_dir():
        raise InvalidArgumentError(f"不是目录: {root}")
    return resolved


def _check_syntax(raw: str) -> list[str]:
    if not raw or "\x00" in raw:
        raise PathSecurityError("路径为空或包含非法字符")
    windows_view = PureWindowsPath(raw)
    if windows_view.drive or windows_view.root or raw.startswith(("\\\\", "//")):
        raise PathSecurityError(f"只允许仓库内的相对路径: {raw!r}")
    parts = [p for p in PurePosixPath(raw.replace("\\", "/")).parts if p != "."]
    if ".." in parts:
        raise PathSecurityError(f"路径不允许包含 ..: {raw!r}")
    for part in parts:
        if ":" in part:
            raise PathSecurityError(f"路径不允许包含冒号: {raw!r}")
        if part.split(".")[0].lower() in _RESERVED_NAMES:
            raise PathSecurityError(f"路径包含保留设备名: {raw!r}")
    return parts


def resolve_inside(root: Path, candidate: str | Path, *, must_exist: bool = True) -> Path:
    """把仓库相对路径解析为绝对路径，并保证它指向仓库内的常规文件。

    root 必须是已经规范化的绝对路径（来自 resolve_root 或等价处理）。
    must_exist=True 时，文件不存在抛 NotFoundError，存在但不是常规文件抛 InvalidArgumentError。
    """
    parts = _check_syntax(os.fspath(candidate))
    current = root
    for part in parts:
        current = current / part
        if _is_link(current):
            raise PathSecurityError(f"路径中包含符号链接或目录联接，已拒绝: {candidate!r}")

    resolved = current.resolve()
    if not is_within(root, resolved):
        raise PathSecurityError(f"路径越出仓库根目录，已拒绝: {candidate!r}")

    if must_exist:
        if not current.exists():
            raise NotFoundError(f"文件不存在: {candidate}")
        if not current.is_file():
            raise InvalidArgumentError(f"不是常规文件: {candidate}")
    return current


def to_relpath(path: Path, root: Path) -> str:
    """绝对路径转为仓库内的 POSIX 相对路径。"""
    return path.relative_to(root).as_posix()


def module_name_from_relpath(rel_path: str, *, src_root: str | None = None) -> str:
    """由相对路径推出模块名：``pkg/mod.py`` -> ``pkg.mod``，``pkg/__init__.py`` -> ``pkg``。

    src_root 是需要剥掉的前缀目录（例如 ``src``），用于 src 布局的项目。
    """
    parts = PurePosixPath(rel_path).parts
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts = (*parts[:-1], parts[-1].removesuffix(".py"))
    if src_root and len(parts) > 1 and parts[0] == src_root:
        parts = parts[1:]
    return ".".join(p for p in parts if p)
