"""会启动子进程的工具：运行 pytest、运行 ruff、读取 Git 差异。

安全约束（SECURITY_DESIGN.md 第 4 节）：
- ``run_pytest`` / ``run_ruff`` 只在项目被用户开启“信任代码执行”后可用；
  开关在每次调用时从数据库读取，模型无法修改。
- 路径必须是已索引的文件，或仓库内已存在的目录，并经过路径安全校验。
- 模型只能选择白名单内的开关；最终命令由 ``execution.runner`` 以参数列表构造，没有 shell。
- 工具本身没有任何写入文件的代码路径，但 pytest 会执行项目代码，项目代码可以写文件；
  禁用缓存与字节码只避免工具附带的写入，不构成“仓库不会被修改”的保证。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from repopilot.agent.context import ToolContext
from repopilot.agent.tools import Tool, object_schema
from repopilot.core.paths import resolve_inside, to_relpath
from repopilot.db.models import File
from repopilot.exceptions import NotFoundError, ToolError, ToolPermissionDeniedError
from repopilot.execution.runner import SPECS, build_command, run_command, run_git

GIT_TIMEOUT_SECONDS = 30
MAX_PATHS = 20


def _require_trust(session: Session, ctx: ToolContext, tool_name: str) -> None:
    project = ctx.project_service.get_project(session, ctx.project_id)
    if not project.trust_code_execution:
        raise ToolPermissionDeniedError(
            f"项目未开启“允许运行 pytest / ruff”，{tool_name} 不可用。"
            "请直接基于代码分析，不要重复调用。",
            details={"trust_code_execution": False},
        )


def _resolve_paths(session: Session, ctx: ToolContext, paths: list[str]) -> list[str]:
    """校验 paths：每一项必须是仓库内已存在的目录，或已索引的文件。返回去重后的相对路径。"""
    resolved: list[str] = []
    for raw in paths:
        path = resolve_inside(ctx.root, raw, must_exist=False)
        rel = to_relpath(path, ctx.root)
        if path.is_dir():
            pass
        elif path.is_file():
            indexed = session.scalar(
                select(File.id).where(File.project_id == ctx.project_id, File.rel_path == rel)
            )
            if indexed is None:
                raise NotFoundError(f"文件未被索引，不能作为目标: {raw}")
        else:
            raise NotFoundError(f"路径不存在: {raw}")
        if rel not in resolved:
            resolved.append(rel)
    return resolved


def _timeout(ctx: ToolContext, maximum: float) -> float:
    """子进程超时不超过规格上限，也不超过整个任务的剩余时间。"""
    remaining = ctx.remaining_seconds()
    if remaining is None:
        return maximum
    return max(min(maximum, remaining), 1.0)


def _display(argv: list[str]) -> str:
    """给人看的命令行：用 ``python`` 代替解释器绝对路径，含空格的参数加引号。"""
    parts = ["python", *argv[1:]]
    return " ".join(f'"{p}"' if " " in p else p for p in parts)


def run_pytest(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    _require_trust(session, ctx, "run_pytest")
    paths = _resolve_paths(session, ctx, args.get("paths", []))
    argv = build_command(
        SPECS["pytest"], paths=paths, flags=args.get("args", []), keyword=args.get("keyword")
    )
    result = run_command(
        argv,
        cwd=ctx.root,
        timeout=_timeout(ctx, SPECS["pytest"].max_timeout_seconds),
        max_output_bytes=ctx.settings.agent_tool_result_max_bytes,
    )
    return {"command": _display(argv), **result.to_dict()}


def run_ruff(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    _require_trust(session, ctx, "run_ruff")
    paths = _resolve_paths(session, ctx, args.get("paths", []))
    argv = build_command(SPECS["ruff"], paths=paths, flags=args.get("args", []))
    result = run_command(
        argv,
        cwd=ctx.root,
        timeout=_timeout(ctx, SPECS["ruff"].max_timeout_seconds),
        max_output_bytes=ctx.settings.agent_tool_result_max_bytes,
    )
    return {"command": _display(argv), **result.to_dict()}


def get_git_diff(session: Session, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    git_args = ["diff"]
    if args.get("path"):
        rel = to_relpath(resolve_inside(ctx.root, args["path"], must_exist=False), ctx.root)
        # ``--`` 让路径不会被 git 解释成选项
        git_args += ["--", rel]
    result = run_git(
        git_args,
        cwd=ctx.root,
        timeout=_timeout(ctx, GIT_TIMEOUT_SECONDS),
        max_output_bytes=ctx.settings.agent_tool_result_max_bytes,
    )
    if result.returncode != 0:
        raise ToolError(
            f"git diff 失败: {result.stderr.strip()[:300] or f'退出码 {result.returncode}'}",
            details={"returncode": result.returncode},
        )
    return {"command": f"git diff {' '.join(git_args[1:])}".rstrip(), **result.to_dict()}


def _flag_enum(spec_name: str) -> dict[str, Any]:
    return {"type": "string", "enum": sorted(SPECS[spec_name].allowed_flags)}


_PATHS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string", "minLength": 1, "maxLength": 500},
    "maxItems": MAX_PATHS,
    "description": "相对仓库根目录的文件或目录；为空时针对整个项目",
}

RUN_PYTEST = Tool(
    name="run_pytest",
    description=(
        "运行项目的 pytest 测试。paths 是相对路径（已索引的文件或已存在的目录），"
        "为空时运行整个项目；args 只能从允许的开关中选择；keyword 对应 pytest 的 -k 表达式，"
        "用来只运行名称匹配的测试。测试通过与否都作为结果返回（returncode、stdout、stderr）。"
        "只有用户开启了项目的“允许运行测试”开关时才可用，否则返回权限错误——此时请直接基于代码分析，不要重复尝试。"
        "注意：测试在 RepoPilot 的 Python 环境中运行，项目自身的依赖需要已安装在该环境中。"
    ),
    parameters=object_schema(
        {
            "paths": _PATHS_SCHEMA,
            "args": {"type": "array", "items": _flag_enum("pytest"), "maxItems": 10},
            "keyword": {
                "type": "string",
                "maxLength": 100,
                "description": 'pytest -k 表达式，例如 "login and not slow"',
            },
        }
    ),
    handler=run_pytest,
)

RUN_RUFF = Tool(
    name="run_ruff",
    description=(
        "用 ruff 对项目做静态检查（只检查，不修改任何文件）。"
        "paths 是相对路径（已索引的文件或已存在的目录），为空时检查整个项目；"
        "args 只能从允许的开关中选择。检查结果作为结果返回。"
        "只有用户开启了项目的“允许运行测试”开关时才可用，否则返回权限错误——此时请直接基于代码分析，不要重复尝试。"
    ),
    parameters=object_schema(
        {
            "paths": _PATHS_SCHEMA,
            "args": {"type": "array", "items": _flag_enum("ruff"), "maxItems": 10},
        }
    ),
    handler=run_ruff,
)

GET_GIT_DIFF = Tool(
    name="get_git_diff",
    description=(
        "读取工作区中未提交的改动（git diff，只读）。path 非空时只看该文件。"
        "用于了解用户最近改了什么、定位可能引入问题的修改。"
    ),
    parameters=object_schema(
        {
            "path": {
                "type": "string",
                "maxLength": 500,
                "description": "相对仓库根目录的文件路径；为空时查看全部改动",
            }
        }
    ),
    handler=get_git_diff,
)

COMMAND_TOOLS: tuple[Tool, ...] = (RUN_PYTEST, RUN_RUFF, GET_GIT_DIFF)
