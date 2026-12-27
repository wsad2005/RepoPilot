"""Agent 工具。

每个工具由三部分组成：名称与说明（给模型看）、参数的 JSON Schema（用于校验模型给出的参数）、
以及执行函数。工具只能读取代码库与运行白名单内的检查命令，没有任何修改文件的能力。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from repopilot.agent.context import ToolContext

# (会话, 校验后的参数, 上下文) -> 可序列化为 JSON 的结果
ToolHandler = Callable[[Session, dict[str, Any], ToolContext], dict[str, Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    # JSON Schema（draft 2020-12）。一律 ``additionalProperties: false``，模型给出的未知字段会被拒绝
    parameters: dict[str, Any]
    handler: ToolHandler


def object_schema(properties: dict[str, Any], *, required: tuple[str, ...] = ()) -> dict[str, Any]:
    """构造一个不接受额外字段的对象参数 Schema。"""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema
