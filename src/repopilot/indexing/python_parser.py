"""Python 结构解析：把源码解析成带符号信息的代码块，并提取导入语句。

使用标准库 ast，一次解析同时产出代码块和导入记录。
语法错误的处理不在这里：调用方捕获 SyntaxError 后降级为文本切块。
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field

# 代码块类型
KIND_MODULE = "module"
KIND_CLASS = "class"
KIND_FUNCTION = "function"
KIND_METHOD = "method"
KIND_TEXT = "text"

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True)
class ChunkData:
    """尚未写入数据库的代码块。字段与 CodeChunk 模型一一对应。"""

    kind: str
    start_line: int
    end_line: int
    content: str
    name: str | None = None
    qualified_name: str | None = None
    signature: str | None = None  # JSON
    docstring: str | None = None
    parent: str | None = None


@dataclass(frozen=True)
class ImportData:
    """一条导入语句。

    level 为相对导入层级，绝对导入为 0；names 是 ``from X import a, b`` 中导入的名字，
    它们可能是子模块，解析项目内路径时需要用到。
    """

    module: str
    level: int
    line: int
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class PythonAnalysis:
    chunks: list[ChunkData] = field(default_factory=list)
    imports: list[ImportData] = field(default_factory=list)


def _annotate(arg: ast.arg, default: ast.expr | None) -> str:
    text = arg.arg
    if arg.annotation is not None:
        text += f": {ast.unparse(arg.annotation)}"
    if default is not None:
        text += f" = {ast.unparse(default)}"
    return text


def _format_params(args: ast.arguments) -> list[str]:
    """把参数列表还原成可读的签名片段，例如 ``['self', 'path: str', 'limit: int = 10']``。"""
    out: list[str] = []
    positional = args.posonlyargs + args.args
    first_with_default = len(positional) - len(args.defaults)
    for i, arg in enumerate(positional):
        default = args.defaults[i - first_with_default] if i >= first_with_default else None
        out.append(_annotate(arg, default))
        if args.posonlyargs and i == len(args.posonlyargs) - 1:
            out.append("/")
    if args.vararg is not None:
        out.append("*" + _annotate(args.vararg, None))
    elif args.kwonlyargs:
        out.append("*")
    out.extend(_annotate(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True))
    if args.kwarg is not None:
        out.append("**" + _annotate(args.kwarg, None))
    return out


def _definition_start(node: ast.stmt) -> int:
    """定义块的起始行：有装饰器时从第一个装饰器开始，而不是从 def/class 行开始。"""
    decorator_lines = [d.lineno for d in getattr(node, "decorator_list", [])]
    return min(decorator_lines + [node.lineno])


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    returns = ast.unparse(node.returns) if node.returns else None
    return json.dumps({"params": _format_params(node.args), "returns": returns}, ensure_ascii=False)


def _class_signature(node: ast.ClassDef) -> str:
    return json.dumps({"bases": [ast.unparse(b) for b in node.bases]}, ensure_ascii=False)


def analyze_python(source: str, module_path: str) -> PythonAnalysis:
    """解析一个 Python 模块。

    module_path 是模块的全限定名（例如 ``pkg.mod``），用于拼接符号的全限定名。
    行号为 1 起始、包含结束行；代码内容中的换行统一为 ``\\n``。
    嵌套在函数内部的定义不单独成块，它们包含在外层函数块中，避免代码块重叠。
    """
    tree = ast.parse(source)
    lines = source.splitlines()
    chunks: list[ChunkData] = []
    imports: list[ImportData] = []

    def qualified(name: str) -> str:
        return f"{module_path}.{name}" if module_path else name

    def add(
        kind: str, node: ast.stmt, name: str | None, qname: str | None, **extra: str | None
    ) -> None:
        start, end = _definition_start(node), node.end_lineno
        chunks.append(
            ChunkData(
                kind=kind,
                start_line=start,
                end_line=end,
                content="\n".join(lines[start - 1 : end]),
                name=name,
                qualified_name=qname,
                **extra,
            )
        )

    top_level_starts: list[int] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            top_level_starts.append(_definition_start(node))
            qname = qualified(node.name)
            add(
                KIND_CLASS,
                node,
                node.name,
                qname,
                signature=_class_signature(node),
                docstring=ast.get_docstring(node),
            )
            for sub in node.body:
                if isinstance(sub, _FUNCTION_NODES):
                    add(
                        KIND_METHOD,
                        sub,
                        sub.name,
                        f"{qname}.{sub.name}",
                        signature=_function_signature(sub),
                        docstring=ast.get_docstring(sub),
                        parent=qname,
                    )
        elif isinstance(node, _FUNCTION_NODES):
            top_level_starts.append(_definition_start(node))
            add(
                KIND_FUNCTION,
                node,
                node.name,
                qualified(node.name),
                signature=_function_signature(node),
                docstring=ast.get_docstring(node),
            )

    # 模块头部：文档字符串、导入与模块级常量，到第一个顶层定义之前
    header_end = min(top_level_starts, default=len(lines) + 1) - 1
    header = lines[:header_end]
    if any(line.strip() for line in header):
        chunks.insert(
            0,
            ChunkData(
                kind=KIND_MODULE,
                start_line=1,
                end_line=header_end,
                content="\n".join(header),
                name=module_path.rsplit(".", 1)[-1] or None,
                qualified_name=module_path or None,
                docstring=ast.get_docstring(tree),
            ),
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(ImportData(alias.name, 0, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.append(
                ImportData(
                    node.module or "", node.level, node.lineno, tuple(a.name for a in node.names)
                )
            )

    imports.sort(key=lambda i: (i.line, i.module))
    return PythonAnalysis(chunks=chunks, imports=imports)
