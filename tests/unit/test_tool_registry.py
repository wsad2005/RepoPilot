"""ToolRegistry 单元测试：注册、未知工具、JSON 与 Schema 校验、OpenAI 工具定义、分发执行。"""

from __future__ import annotations

import json

import pytest
from jsonschema.exceptions import SchemaError
from sqlalchemy.orm import Session

from repopilot.agent.context import ToolContext
from repopilot.agent.registry import ToolRegistry
from repopilot.agent.tools import Tool, object_schema
from repopilot.exceptions import InvalidToolArgumentsError, UnknownToolError

MAX_DEPTH_SCHEMA = object_schema(
    {
        "max_depth": {"type": "integer", "minimum": 1, "maximum": 8},
        "prefix": {"type": "string", "maxLength": 10},
    }
)
REQUIRED_SCHEMA = object_schema({"query": {"type": "string", "minLength": 1}}, required=("query",))


def make_tool(name: str = "demo", *, schema: dict | None = None, handler=None):
    calls: list[dict] = []

    def default_handler(session: Session, args: dict, ctx) -> dict:
        calls.append(args)
        return {"echo": args, "has_session": session is not None, "project": ctx.project_id}

    return Tool(
        name=name,
        description="演示工具",
        parameters=schema or MAX_DEPTH_SCHEMA,
        handler=handler or default_handler,
    ), calls


def test_registered_tool_is_listed_and_described_in_openai_format():
    registry = ToolRegistry()
    tool, _ = make_tool()
    registry.register(tool)
    assert registry.names == ["demo"]
    assert registry.get("demo") is tool
    assert registry.openai_tools() == [
        {
            "type": "function",
            "function": {
                "name": "demo",
                "description": "演示工具",
                "parameters": MAX_DEPTH_SCHEMA,
            },
        }
    ]


def test_duplicate_registration_is_rejected():
    registry = ToolRegistry()
    registry.register(make_tool()[0])
    with pytest.raises(ValueError, match="重复注册"):
        registry.register(make_tool()[0])


def test_invalid_schema_is_rejected_at_registration():
    registry = ToolRegistry()
    bad = Tool(name="bad", description="", parameters={"type": "no-such-type"}, handler=None)
    with pytest.raises(SchemaError):
        registry.register(bad)
    assert registry.names == []


def test_unknown_tool_is_reported_with_the_available_list():
    registry = ToolRegistry()
    registry.register(make_tool("alpha")[0])
    registry.register(make_tool("beta")[0])
    with pytest.raises(UnknownToolError) as info:
        registry.validate("gamma", "{}")
    assert info.value.code == "unknown_tool"
    assert info.value.details == {"unknown_tool": "gamma", "available": ["alpha", "beta"]}


def test_validate_accepts_valid_arguments_and_empty_arguments():
    registry = ToolRegistry()
    registry.register(make_tool()[0])
    assert registry.validate("demo", '{"prefix": "shop", "max_depth": 3}') == {
        "prefix": "shop",
        "max_depth": 3,
    }
    # 模型在没有参数时可能给出空串；没有必填字段的工具接受空参数
    assert registry.validate("demo", "") == {}
    assert registry.validate("demo", "   ") == {}


def test_validate_rejects_missing_required_arguments():
    registry = ToolRegistry()
    registry.register(make_tool("need_query", schema=REQUIRED_SCHEMA)[0])
    for raw in ("", "{}"):
        with pytest.raises(InvalidToolArgumentsError) as info:
            registry.validate("need_query", raw)
        assert info.value.details["errors"][0]["path"] == "(根)"
        assert "required" in info.value.details["errors"][0]["message"]
    assert registry.validate("need_query", '{"query": "login"}') == {"query": "login"}


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]", '"text"', "12"])
def test_validate_rejects_non_object_or_malformed_json(raw):
    registry = ToolRegistry()
    registry.register(make_tool()[0])
    with pytest.raises(InvalidToolArgumentsError) as info:
        registry.validate("demo", raw)
    assert info.value.code == "invalid_tool_arguments"
    assert info.value.details["tool"] == "demo"


@pytest.mark.parametrize(
    ("args", "path"),
    [
        ({"prefix": "shop", "max_depth": 9}, "max_depth"),  # 超出范围
        ({"prefix": "shop", "max_depth": "3"}, "max_depth"),  # 类型错误
        ({"prefix": "shop", "max_depth": True}, "max_depth"),  # 布尔不是整数
        ({"prefix": "x" * 11}, "prefix"),  # 超长
    ],
)
def test_validate_reports_schema_violations_with_paths(args, path):
    registry = ToolRegistry()
    registry.register(make_tool()[0])
    with pytest.raises(InvalidToolArgumentsError) as info:
        registry.validate("demo", json.dumps(args))
    error = info.value
    assert error.code == "invalid_tool_arguments"
    assert error.details["errors"][0]["path"] == path
    assert "不符合要求" in error.message


def test_validate_names_the_unexpected_extra_property():
    registry = ToolRegistry()
    registry.register(make_tool()[0])
    with pytest.raises(InvalidToolArgumentsError) as info:
        registry.validate("demo", '{"prefix": "shop", "extra": 1}')
    message = info.value.details["errors"][0]["message"]
    assert "extra" in message  # 告诉模型是哪个字段不被接受


def test_execute_dispatches_validated_arguments_to_the_handler():
    registry = ToolRegistry()
    tool, calls = make_tool()
    registry.register(tool)
    ctx = ToolContext(
        project_id=7,
        project_name="p",
        root=None,  # type: ignore[arg-type]
        settings=None,  # type: ignore[arg-type]
        project_service=None,  # type: ignore[arg-type]
        search_service=None,  # type: ignore[arg-type]
    )
    args = registry.validate("demo", '{"prefix": "shop"}')
    result = registry.execute("demo", args, "SESSION", ctx)  # type: ignore[arg-type]
    assert calls == [{"prefix": "shop"}]
    assert result == {"echo": {"prefix": "shop"}, "has_session": True, "project": 7}


def test_object_schema_disallows_extra_properties_by_default():
    schema = object_schema({"q": {"type": "string"}}, required=("q",))
    assert schema == {
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "additionalProperties": False,
        "required": ["q"],
    }
