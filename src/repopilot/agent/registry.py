"""工具注册表：登记工具、校验参数、生成模型可读的工具定义。

校验分两步，失败都会转成 ``ToolError`` 子类，由运行器作为工具结果回传给模型：
1. 工具名必须已注册；
2. ``arguments`` 必须是合法 JSON 对象，且符合该工具的 JSON Schema。

模型给出的参数被视为不可信输入：只保留 Schema 允许的字段，类型与取值范围由 jsonschema 检查。
"""

from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator
from sqlalchemy.orm import Session

from repopilot.agent.context import ToolContext
from repopilot.agent.tools import Tool
from repopilot.exceptions import InvalidToolArgumentsError, UnknownToolError


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具重复注册: {tool.name}")
        # 在注册时就验证 Schema 本身合法，避免工具定义写错却在模型调用时才暴露
        Draft202012Validator.check_schema(tool.parameters)
        self._tools[tool.name] = tool

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise UnknownToolError(
                f"未知工具: {name}",
                details={"unknown_tool": name, "available": self.names},
            ) from exc

    def validate(self, name: str, arguments: str) -> dict[str, Any]:
        """解析并校验模型给出的参数字符串，返回校验后的参数字典。"""
        tool = self.get(name)
        raw = (arguments or "").strip()
        if not raw:
            args: Any = {}
        else:
            try:
                args = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise InvalidToolArgumentsError(
                    f"工具 {name} 的参数不是合法 JSON: {exc.msg}",
                    details={"tool": name, "position": exc.pos},
                ) from exc
        if not isinstance(args, dict):
            raise InvalidToolArgumentsError(
                f"工具 {name} 的参数必须是 JSON 对象", details={"tool": name}
            )
        errors = sorted(Draft202012Validator(tool.parameters).iter_errors(args), key=_error_path)
        if errors:
            raise InvalidToolArgumentsError(
                f"工具 {name} 的参数不符合要求: " + "; ".join(_describe(e) for e in errors),
                details={
                    "tool": name,
                    "errors": [{"path": _error_path(e), "message": e.message} for e in errors],
                },
            )
        return args

    def openai_tools(self) -> list[dict[str, Any]]:
        """OpenAI function calling 格式的工具定义列表。"""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def execute(self, name: str, args: dict[str, Any], session: Session, ctx: ToolContext):
        """执行已校验的参数。调用方必须先经过 ``validate``。"""
        return self.get(name).handler(session, args, ctx)


def _error_path(error) -> str:
    return ".".join(str(part) for part in error.absolute_path) or "(根)"


def _describe(error) -> str:
    return f"{_error_path(error)}: {error.message}"


def build_tool_registry() -> ToolRegistry:
    """注册全部内置工具（ARCHITECTURE.md 8.3 列出的 9 个）。"""
    # 延迟导入：工具模块依赖本模块的 Tool 类型，模块级互相导入会形成循环
    from repopilot.agent.tools import code_tools, command_tools

    registry = ToolRegistry()
    for tool in (*code_tools.CODE_TOOLS, *command_tools.COMMAND_TOOLS):
        registry.register(tool)
    return registry
