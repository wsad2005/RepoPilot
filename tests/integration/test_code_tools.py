"""只读代码工具的集成测试：真实 SQLite 索引 + 示例仓库，参数先经过 ToolRegistry 的 Schema 校验。

这些测试验证工具的约束（路径安全、只读已索引文件、数量上限）与返回结构，
不涉及模型——工具是否被正确选用由 Agent 循环的测试覆盖。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import SAMPLE_FILES
from repopilot.agent.context import ToolContext
from repopilot.agent.registry import ToolRegistry
from repopilot.agent.tools import Tool
from repopilot.agent.tools import code_tools as code_tools_module
from repopilot.config import Settings
from repopilot.core.paths import resolve_root
from repopilot.db.session import session_scope
from repopilot.exceptions import (
    InvalidArgumentError,
    InvalidToolArgumentsError,
    NotFoundError,
    PathSecurityError,
)
from repopilot.main import create_app


def sample_line(rel_path: str, needle: str) -> int:
    """示例仓库中包含 ``needle`` 的第一行的行号。"""
    lines = SAMPLE_FILES[rel_path].splitlines()
    return next(i for i, line in enumerate(lines, start=1) if needle in line)


@dataclass
class ToolEnv:
    engine: object
    project_id: int
    project_name: str
    root: Path
    settings: Settings
    project_service: object
    search_service: object


@pytest.fixture
def env(tmp_path, sample_repo) -> ToolEnv:
    settings = Settings(repopilot_data_dir=tmp_path / "data", _env_file=None)
    with TestClient(create_app(settings)) as client:
        body = client.post("/api/projects", json={"root_path": str(sample_repo)}).json()
        state = client.app.state
        yield ToolEnv(
            engine=state.engine,
            project_id=body["id"],
            project_name=body["name"],
            root=resolve_root(sample_repo),
            settings=settings,
            project_service=state.project_service,
            search_service=state.search_service,
        )


def make_ctx(env: ToolEnv, **overrides) -> ToolContext:
    fields = {
        "project_id": env.project_id,
        "project_name": env.project_name,
        "root": env.root,
        "settings": env.settings,
        "project_service": env.project_service,
        "search_service": env.search_service,
    }
    fields.update(overrides)
    return ToolContext(**fields)  # type: ignore[arg-type]


def call(env: ToolEnv, tool: Tool, args: dict) -> dict:
    """像运行器一样：先校验参数，再在独立会话中执行。"""
    registry = ToolRegistry()
    registry.register(tool)
    validated = registry.validate(tool.name, json.dumps(args))
    with session_scope(env.engine) as session:
        return registry.execute(tool.name, validated, session, make_ctx(env))


def tool(name: str) -> Tool:
    return next(t for t in code_tools_module.CODE_TOOLS if t.name == name)


# ---------- list_files ----------


def test_list_files_returns_indexed_files_sorted_with_limits(env):
    body = call(env, tool("list_files"), {})
    assert body["total"] == body["count"] == len(SAMPLE_FILES) == 10
    assert body["has_more"] is False
    assert [f["path"] for f in body["files"]] == sorted(SAMPLE_FILES)
    assert body["files"][0] == {
        "path": "README.md",
        "suffix": ".md",
        "size_bytes": (env.root / "README.md").stat().st_size,
        "parse_status": "text",
    }


def test_list_files_filters_by_suffix_and_prefix(env):
    py = call(env, tool("list_files"), {"suffix": ".py"})
    assert py["total"] == 8 and all(f["path"].startswith("shop/") for f in py["files"])
    limited = call(env, tool("list_files"), {"prefix": "shop/", "limit": 3})
    assert (limited["total"], limited["count"], limited["has_more"]) == (8, 3, True)
    assert call(env, tool("list_files"), {"prefix": "nothing/"})["total"] == 0


@pytest.mark.parametrize(
    "prefix", ["../", "..\\", "C:/Windows", "\\\\server\\share", "shop/../../x"]
)
def test_list_files_rejects_prefix_outside_the_repository(env, prefix):
    with pytest.raises(PathSecurityError):
        call(env, tool("list_files"), {"prefix": prefix})


# ---------- search_code ----------


def test_search_code_returns_snippets_with_locations(env):
    body = call(env, tool("search_code"), {"query": "login"})
    assert body["retrieval_mode"] == "keyword" and body["warnings"] == []
    assert body["count"] == len(body["results"]) > 0
    first = body["results"][0]
    assert (first["path"], first["start_line"], first["end_line"]) == ("shop/auth.py", 16, 23)
    assert "def login(" in first["content"] and first["content_truncated"] is False
    assert call(env, tool("search_code"), {"query": "login", "top_k": 1})["count"] == 1


def test_search_code_without_searchable_tokens_returns_nothing(env):
    body = call(env, tool("search_code"), {"query": "the"})
    assert body["count"] == 0 and body["tokens"] == []


def test_search_code_clips_long_snippets(env, monkeypatch):
    monkeypatch.setattr(code_tools_module, "SEARCH_SNIPPET_CHARS", 20)
    first = call(env, tool("search_code"), {"query": "login"})["results"][0]
    assert first["content_truncated"] is True
    assert first["content"].startswith("def login(username")
    assert "read_file" in first["content"]


# ---------- read_file ----------


def test_read_file_returns_whole_file_by_default(env):
    body = call(env, tool("read_file"), {"path": "shop/auth.py"})
    expected = SAMPLE_FILES["shop/auth.py"].splitlines()
    assert (body["start_line"], body["end_line"], body["total_lines"]) == (
        1,
        len(expected),
        len(expected),
    )
    assert body["content"] == "\n".join(expected)
    assert body["has_more"] is False and body["next_start_line"] is None
    assert body["stale"] is False


def test_read_file_honours_line_range(env):
    login = sample_line("shop/auth.py", "def login")
    body = call(
        env, tool("read_file"), {"path": "shop/auth.py", "start_line": login, "end_line": 23}
    )
    total = len(SAMPLE_FILES["shop/auth.py"].splitlines())
    assert (body["start_line"], body["end_line"], body["total_lines"]) == (login, 23, total)
    assert body["content"].startswith("def login(username: str, password: str) -> str | None:")
    assert body["content"].endswith("    return None")
    # 超出文件末尾的 end_line 被截到最后一行
    tail = call(
        env, tool("read_file"), {"path": "shop/auth.py", "start_line": total - 1, "end_line": 100}
    )
    assert (tail["start_line"], tail["end_line"]) == (total - 1, total)


def test_read_file_pages_through_long_files(env, monkeypatch):
    monkeypatch.setattr(code_tools_module, "READ_MAX_LINES", 5)
    body = call(env, tool("read_file"), {"path": "shop/auth.py"})
    assert body["has_more"] is True and body["next_start_line"] == 6
    assert body["end_line"] == 5 and len(body["content"].split("\n")) == 5
    rest = call(env, tool("read_file"), {"path": "shop/auth.py", "start_line": 6})
    assert rest["has_more"] is True and rest["next_start_line"] == 11


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"start_line": 1000}, "超出文件行数"),
        ({"start_line": 10, "end_line": 5}, "不能小于"),
    ],
)
def test_read_file_rejects_impossible_ranges(env, args, message):
    with pytest.raises(InvalidToolArgumentsError, match=message):
        call(env, tool("read_file"), {"path": "shop/auth.py", **args})


def test_read_file_refuses_files_that_are_not_indexed(env, sample_repo):
    # 敏感文件即使在仓库内也不会被索引，因此模型读不到它
    (sample_repo / ".env").write_text("SECRET=1", encoding="utf-8")
    with pytest.raises(NotFoundError, match="未被索引"):
        call(env, tool("read_file"), {"path": ".env"})
    # 不存在的文件同样被拒绝（在路径解析阶段）
    with pytest.raises(NotFoundError, match="不存在"):
        call(env, tool("read_file"), {"path": "new_file.py"})


@pytest.mark.parametrize(
    "path", ["../outside.txt", "..\\outside.txt", "C:/Windows/win.ini", "/etc/passwd"]
)
def test_read_file_rejects_paths_outside_the_repository(env, path):
    with pytest.raises(PathSecurityError):
        call(env, tool("read_file"), {"path": path})


def test_read_file_rejects_directories_and_missing_files(env):
    with pytest.raises(InvalidArgumentError, match="不是常规文件"):
        call(env, tool("read_file"), {"path": "shop"})
    (env.root / "shop" / "link.py").write_text("x", encoding="utf-8")  # 存在但未索引
    with pytest.raises(NotFoundError, match="未被索引"):
        call(env, tool("read_file"), {"path": "shop/link.py"})


def test_read_file_reports_stale_files(env, sample_repo):
    (sample_repo / "shop" / "auth.py").write_text("# changed\n", encoding="utf-8")
    body = call(env, tool("read_file"), {"path": "shop/auth.py"})
    assert body["stale"] is True


# ---------- get_symbol ----------


def test_get_symbol_returns_full_definition(env):
    body = call(env, tool("get_symbol"), {"qualified_name": "shop.auth.login"})
    assert body["count"] == 1
    definition = body["definitions"][0]
    assert (definition["path"], definition["start_line"], definition["kind"]) == (
        "shop/auth.py",
        sample_line("shop/auth.py", "def login"),
        "function",
    )
    assert definition["content"].startswith("def login(")
    assert "password" in (definition["signature"] or "")


def test_get_symbol_handles_unknown_names_and_disambiguation(env):
    assert call(env, tool("get_symbol"), {"qualified_name": "shop.auth.nope"})["count"] == 0
    login = sample_line("shop/auth.py", "def login")
    assert (
        call(env, tool("get_symbol"), {"qualified_name": "shop.auth.login", "start_line": login})[
            "count"
        ]
        == 1
    )
    assert (
        call(env, tool("get_symbol"), {"qualified_name": "shop.auth.login", "start_line": 999})[
            "count"
        ]
        == 0
    )


# ---------- search_references ----------


def test_search_references_finds_definition_importers_and_usages(env):
    body = call(env, tool("search_references"), {"symbol": "get_user_by_name"})
    assert body["hint"] is None
    definition_line = sample_line("shop/users.py", "def get_user_by_name")
    assert [(d["file"], d["start_line"]) for d in body["definitions"]] == [
        ("shop/users.py", definition_line)
    ]
    # shop/auth.py 导入了定义该函数的文件
    assert body["importers"] == [
        {
            "file": "shop/auth.py",
            "line": sample_line("shop/auth.py", "from shop.users import"),
            "module": "shop.users",
        }
    ]
    assert (sample_line("shop/auth.py", "def login"), "shop/auth.py") in {
        (u["start_line"], u["file"]) for u in body["usages"]
    }
    # 定义本身不会出现在引用列表里
    assert all(
        u["start_line"] != definition_line or u["file"] != "shop/users.py" for u in body["usages"]
    )


def test_search_references_can_be_limited_to_one_file(env):
    body = call(
        env, tool("search_references"), {"symbol": "get_user_by_name", "file": "shop/auth.py"}
    )
    assert body["usages"] and all(u["file"] == "shop/auth.py" for u in body["usages"])
    with pytest.raises(PathSecurityError):
        call(env, tool("search_references"), {"symbol": "login", "file": "../x.py"})


def test_search_references_for_unknown_symbol_gives_a_hint(env):
    body = call(env, tool("search_references"), {"symbol": "zzz_no_such_symbol"})
    assert body["definitions"] == [] and body["usages"] == []
    assert "search_code" in body["hint"]


# ---------- get_project_structure ----------


def test_project_structure_lists_directories_up_to_depth(env):
    body = call(env, tool("get_project_structure"), {})
    assert (body["max_depth"], body["total_files"], body["complete"]) == (3, 10, True)
    assert body["tree"]["name"] == env.project_name
    by_name = {child["name"]: child for child in body["tree"]["children"]}
    assert set(by_name) == {"README.md", "config.yaml", "shop"}
    assert by_name["README.md"]["type"] == "file" and by_name["README.md"]["path"] == "README.md"
    shop = by_name["shop"]
    assert shop["type"] == "dir" and len(shop["children"]) == 8
    assert "children_omitted" not in shop


def test_project_structure_omits_deeper_directories(env):
    body = call(env, tool("get_project_structure"), {"max_depth": 1})
    shop = next(c for c in body["tree"]["children"] if c["name"] == "shop")
    assert shop["children"] == [] and shop["children_omitted"] is True
    # 如实报告：因深度限制而未列出的文件有 8 个
    assert (body["complete"], body["omitted_files"]) == (False, 8)
    assert body["total_files"] == 10


def test_project_structure_caps_the_number_of_listed_files(env, monkeypatch):
    monkeypatch.setattr(code_tools_module, "STRUCTURE_MAX_FILES", 3)
    body = call(env, tool("get_project_structure"), {})
    assert (body["complete"], body["omitted_files"]) == (False, 7)
    listed = []

    def walk(node):
        for child in node["children"]:
            if child["type"] == "file":
                listed.append(child["path"])
            else:
                walk(child)

    walk(body["tree"])
    assert listed == ["README.md", "config.yaml", "shop/__init__.py"]
