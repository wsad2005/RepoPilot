"""导入关系解析：把 ``import a.b`` 这样的模块名对应到本项目内的文件。

只能静态解析出“项目内”的目标；标准库与第三方依赖保持未解析状态。
"""

from __future__ import annotations

from pathlib import PurePosixPath

from repopilot.indexing.python_parser import ImportData

_SRC_DIR = "src"


def _module_candidates(parts: tuple[str, ...]) -> list[str]:
    """模块名对应的可能文件：``a/b.py`` 或 ``a/b/__init__.py``。"""
    base = "/".join(parts)
    return [f"{base}.py", f"{base}/__init__.py"]


def _package_parts(rel_path: str) -> tuple[str, ...]:
    """当前文件所在包。``pkg/mod.py`` 与 ``pkg/__init__.py`` 的包都是 ``pkg``。"""
    return PurePosixPath(rel_path).parts[:-1]


def _resolve_one(import_: ImportData, from_rel_path: str, extra: tuple[str, ...]) -> list[str]:
    """给出模块名加上 ``extra`` 后缀后的候选文件路径。"""
    if import_.level:
        # from .x import y（level=1）基于当前包；每多一个点向上一级
        package = _package_parts(from_rel_path)
        if import_.level - 1 > len(package):
            return []
        package = package[: len(package) - (import_.level - 1)]
        module_parts = package + tuple(p for p in import_.module.split(".") if p)
        candidates = _module_candidates((*module_parts, *extra))
    else:
        parts = tuple(p for p in import_.module.split(".") if p)
        if not parts:
            return []
        candidates = _module_candidates((*parts, *extra))
        if parts[0] != _SRC_DIR:
            # 兼容 src 布局：import pkg.mod 实际位于 src/pkg/mod.py
            candidates += _module_candidates((_SRC_DIR, *parts, *extra))
    return candidates


def resolve_import(import_: ImportData, from_rel_path: str, indexed_paths: set[str]) -> str | None:
    """返回导入在项目内对应的相对路径；不在项目内时返回 None。

    ``from pkg import mod`` 优先解析到子模块 ``pkg/mod.py``，找不到再解析到 ``pkg`` 本身。
    indexed_paths 必须包含项目内所有已索引文件，否则新文件之间的相互引用无法解析。
    """
    ordered: list[str] = []
    for name in import_.names:
        ordered += _resolve_one(import_, from_rel_path, (name,))
    ordered += _resolve_one(import_, from_rel_path, ())
    return next((c for c in ordered if c in indexed_paths), None)
