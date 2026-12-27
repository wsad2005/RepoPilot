"""只读的代码查询工具。

这六个工具都只读取索引或已索引的文件，没有任何写入能力：

- ``list_files`` / ``get_project_structure``：了解仓库布局
- ``search_code``：按关键词找相关代码块（与检索接口共用同一个 SearchService）
- ``read_file``：按行号范围阅读已索引的文件；路径必须通过安全校验且出现在索引中
- ``get_symbol``：按全限定名读取符号定义
- ``search_references``：符号的定义、导入关系与引用位置

工具抛出的 ``RepoPilotError`` 由运行器转换为错误结果回传给模型，这里不做捕获。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from repopilot.agent.context import ToolContext
from repopilot.agent.tools import Tool, object_schema
from repopilot.core.paths import resolve_inside, to_relpath
from repopilot.exceptions import InvalidToolArgumentsError

LIST_DEFAULT_LIMIT = 50
LIST_MAX_LIMIT = 200
# 检索结果中每个代码块最多展示的字符数；完整内容由模型按需用 read_file 读取
SEARCH_SNIPPET_CHARS = 1_500
SEARCH_MAX_TOP_K = 20
# read_file 单次最多返回的行数
READ_MAX_LINES = 500
STRUCTURE_DEFAULT_DEPTH = 3
STRUCTURE_MAX_DEPTH = 8
# 目录结构中最多列出的文件数，超过部分只计数
STRUCTURE_MAX_FILES = 500


# ---------- 实现 ----------


def _normalize_prefix(root, prefix: str | None) -> str | None:
    """把目录前缀规范为仓库内的 POSIX 相对路径；越界或含链接时抛出路径错误。"""
    if not prefix or not prefix.strip():
        return None
    resolved = resolve_inside(root, prefix, must_exist=False)
    rel = to_relpath(resolved, root)
    return None if rel == "." else rel


def list_files(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    prefix = _normalize_prefix(ctx.root, args.get("prefix"))
    files = ctx.project_service.list_files(
        session, ctx.project_id, prefix=prefix, suffix=args.get("suffix")
    )
    limit = args.get("limit", LIST_DEFAULT_LIMIT)
    shown = files[:limit]
    return {
        "total": len(files),
        "count": len(shown),
        "has_more": len(files) > len(shown),
        "files": [
            {
                "path": f.rel_path,
                "suffix": f.suffix,
                "size_bytes": f.size_bytes,
                "parse_status": f.parse_status,
            }
            for f in shown
        ],
    }


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n...[内容已截断，请用 read_file 读取完整内容]", True


def search_code(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    found = ctx.search_service.search(
        session, ctx.project_id, args["query"], top_k=args.get("top_k")
    )
    results = []
    for hit in found.hits:
        content, clipped = _clip(hit.content, SEARCH_SNIPPET_CHARS)
        results.append(
            {
                "path": hit.rel_path,
                "start_line": hit.start_line,
                "end_line": hit.end_line,
                "kind": hit.kind,
                "name": hit.name,
                "docstring": hit.docstring,
                "score": round(hit.score, 4),
                "content_truncated": clipped,
                "content": content,
            }
        )
    return {
        "retrieval_mode": found.retrieval_mode,
        "tokens": list(found.tokens),
        "warnings": [{"code": code, "message": message} for code, message in found.warnings],
        "count": len(results),
        "results": results,
    }


def read_file(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    file, content, stale = ctx.project_service.read_file(session, ctx.project_id, args["path"])
    lines = content.splitlines()
    total = len(lines)
    start = args.get("start_line", 1)
    end = args.get("end_line", total)
    if total == 0:
        return {
            "path": file.rel_path,
            "start_line": 0,
            "end_line": 0,
            "total_lines": 0,
            "stale": stale,
            "has_more": False,
            "next_start_line": None,
            "content": "",
        }
    if start > total:
        raise InvalidToolArgumentsError(
            f"start_line 超出文件行数（文件共 {total} 行）", details={"total_lines": total}
        )
    if end < start:
        raise InvalidToolArgumentsError("end_line 不能小于 start_line")
    window = lines[start - 1 : end]
    shown = window[:READ_MAX_LINES]
    has_more = len(window) > len(shown)
    return {
        "path": file.rel_path,
        "start_line": start,
        "end_line": start + len(shown) - 1,
        "total_lines": total,
        "stale": stale,
        "has_more": has_more,
        "next_start_line": start + len(shown) if has_more else None,
        "content": "\n".join(shown),
    }


def get_symbol(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    chunks = ctx.project_service.get_symbol(
        session, ctx.project_id, args["qualified_name"], start_line=args.get("start_line")
    )
    return {
        "qualified_name": args["qualified_name"],
        "count": len(chunks),
        "definitions": [
            {
                "path": chunk.file.rel_path,
                "kind": chunk.kind,
                "name": chunk.name,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "signature": chunk.signature,
                "docstring": chunk.docstring,
                "content": chunk.content,
            }
            for chunk in chunks
        ],
    }


def search_references(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    file_filter = args.get("file")
    if file_filter:
        # 只用于筛选结果、不访问文件，但同样不允许越界路径或链接
        file_filter = to_relpath(resolve_inside(ctx.root, file_filter, must_exist=False), ctx.root)
    found = ctx.project_service.search_references(
        session, ctx.project_id, args["symbol"], file=file_filter
    )
    found["hint"] = (
        None
        if found["definitions"]
        else f"没有名为 {args['symbol']} 的定义；可用 search_code 按关键词查找相近的名称"
    )
    return found


def _count_files(nodes: list[dict]) -> int:
    return sum(1 if n["type"] == "file" else _count_files(n["children"]) for n in nodes)


def _prune(node: dict, depth: int, budget: int) -> tuple[dict, int, int]:
    """裁剪目录树。

    返回 (裁剪后的节点, 被省略的文件数, 实际列出的文件数)。目录不占预算，只有文件计入。
    """
    if node["type"] == "file":
        return node, 0, 1
    children: list[dict] = node["children"]
    if depth <= 0:
        return (
            {**node, "children": [], "children_omitted": bool(children)},
            _count_files(children),
            0,
        )
    kept: list[dict] = []
    omitted = listed = 0
    remaining = budget
    for child in children:
        if child["type"] == "file" and remaining <= 0:
            omitted += 1
            continue
        pruned, child_omitted, child_listed = _prune(child, depth - 1, remaining)
        remaining -= child_listed
        omitted += child_omitted
        listed += child_listed
        kept.append(pruned)
    return {**node, "children": kept}, omitted, listed


def get_project_structure(
    session: Session, args: dict[str, Any], ctx: ToolContext
) -> dict[str, Any]:
    depth = args.get("max_depth", STRUCTURE_DEFAULT_DEPTH)
    tree = ctx.project_service.file_tree(session, ctx.project_id)
    pruned, omitted, _listed = _prune(tree, depth, STRUCTURE_MAX_FILES)
    project = ctx.project_service.get_project(session, ctx.project_id)
    return {
        "max_depth": depth,
        "total_files": project.file_count,
        "complete": omitted == 0,
        "omitted_files": omitted,
        "tree": {**pruned, "name": ctx.project_name},
    }


# ---------- 工具定义 ----------

LIST_FILES = Tool(
    name="list_files",
    description=(
        '列出仓库中已索引的文件。可用 prefix（目录前缀，如 "src/pkg/"）和 suffix（后缀，如 ".py"）'
        "缩小范围；结果数量有上限，has_more 为 true 时可加前缀进一步缩小范围。"
    ),
    parameters=object_schema(
        {
            "prefix": {
                "type": "string",
                "maxLength": 500,
                "description": "相对仓库根目录的路径前缀",
            },
            "suffix": {"type": "string", "maxLength": 32, "description": '文件后缀，如 ".py"'},
            "limit": {"type": "integer", "minimum": 1, "maximum": LIST_MAX_LIMIT},
        }
    ),
    handler=list_files,
)

SEARCH_CODE = Tool(
    name="search_code",
    description=(
        "用关键词在代码库中全文检索，返回最相关的代码块（文件、起止行、代码内容）。"
        "适合按函数名、类名、报错信息或业务词汇定位代码；每个结果只包含部分内容，"
        "需要完整内容时请用 read_file 按起止行读取。"
    ),
    parameters=object_schema(
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 500, "description": "检索词"},
            "top_k": {"type": "integer", "minimum": 1, "maximum": SEARCH_MAX_TOP_K},
        },
        required=("query",),
    ),
    handler=search_code,
)

READ_FILE = Tool(
    name="read_file",
    description=(
        "按行号范围读取仓库中的一个已索引文件（行号从 1 开始，含首尾）。"
        "不指定行号时从文件开头读取；单次返回的行数有上限，"
        "has_more 为 true 时用 next_start_line 继续读取。"
    ),
    parameters=object_schema(
        {
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 500,
                "description": "相对仓库根目录的路径",
            },
            "start_line": {"type": "integer", "minimum": 1},
            "end_line": {"type": "integer", "minimum": 1},
        },
        required=("path",),
    ),
    handler=read_file,
)

GET_SYMBOL = Tool(
    name="get_symbol",
    description=(
        '按全限定名读取符号（函数、类、方法）的完整定义，例如 "pkg.auth.login"、'
        '"pkg.models.User"、"pkg.models.User.save"。'
        "不确定全限定名时先用 search_code 或 search_references。"
    ),
    parameters=object_schema(
        {
            "qualified_name": {"type": "string", "minLength": 1, "maxLength": 300},
            "start_line": {
                "type": "integer",
                "minimum": 1,
                "description": "同一文件内有多个同名定义时，用定义所在行号区分",
            },
        },
        required=("qualified_name",),
    ),
    handler=get_symbol,
)

SEARCH_REFERENCES = Tool(
    name="search_references",
    description=(
        "查找一个符号在哪里定义、哪些文件导入了定义它的文件，以及哪些代码块提到了它。"
        "用于追踪调用关系与影响范围。可选 file 只保留该文件内的引用。"
    ),
    parameters=object_schema(
        {
            "symbol": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": '符号名，如 "login"',
            },
            "file": {"type": "string", "maxLength": 500, "description": "只看这个文件内的引用"},
        },
        required=("symbol",),
    ),
    handler=search_references,
)

GET_PROJECT_STRUCTURE = Tool(
    name="get_project_structure",
    description=(
        "返回仓库的目录树（只包含已索引的文件），用于了解项目布局。"
        "max_depth 控制展开的目录层数；更深的目录只显示名字并标记 children_omitted。"
    ),
    parameters=object_schema(
        {
            "max_depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": STRUCTURE_MAX_DEPTH,
                "description": f"展开的目录层数，默认 {STRUCTURE_DEFAULT_DEPTH}",
            }
        }
    ),
    handler=get_project_structure,
)

CODE_TOOLS: tuple[Tool, ...] = (
    LIST_FILES,
    SEARCH_CODE,
    READ_FILE,
    GET_SYMBOL,
    SEARCH_REFERENCES,
    GET_PROJECT_STRUCTURE,
)
