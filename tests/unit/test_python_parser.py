"""Python 结构解析测试。"""

import ast
import json

import pytest

from repopilot.indexing.parser import PARSE_FALLBACK, PARSE_OK, PARSE_TEXT, parse_file
from repopilot.indexing.python_parser import (
    KIND_CLASS,
    KIND_FUNCTION,
    KIND_METHOD,
    KIND_MODULE,
    analyze_python,
)

SAMPLE = '''"""Auth helpers."""

import os
from typing import Any

TOKEN = "abc"


def login(user: str, password: str, *args, retry: int = 3, **kwargs: Any) -> bool:
    """Log a user in.

    Multi-line docstring.
    """

    def inner():  # 嵌套函数不单独成块
        return 1
    return True


async def logout(user):
    pass


class Base:
    pass


@property
def decorated_name():  # 装饰器行也计入代码块
    return 1


class UserService(Base):
    """Manages users."""

    def __init__(self, db):
        self.db = db

    @staticmethod
    def find(user_id: int = 0):
        return user_id

    async def delete(self, /, user_id, *, cascade=False):
        pass


def tail():
    import json
    from . import sibling
    from ..pkg import thing
'''


@pytest.fixture
def analysis():
    return analyze_python(SAMPLE, "pkg.auth")


def kinds(analysis):
    return [(c.kind, c.name) for c in analysis.chunks]


def test_symbols_are_found_with_types(analysis):
    assert kinds(analysis) == [
        (KIND_MODULE, "auth"),
        (KIND_FUNCTION, "login"),
        (KIND_FUNCTION, "logout"),
        (KIND_CLASS, "Base"),
        (KIND_FUNCTION, "decorated_name"),
        (KIND_CLASS, "UserService"),
        (KIND_METHOD, "__init__"),
        (KIND_METHOD, "find"),
        (KIND_METHOD, "delete"),
        (KIND_FUNCTION, "tail"),
    ]


def test_line_ranges_match_source(analysis):
    lines = SAMPLE.splitlines()
    for chunk in analysis.chunks:
        assert chunk.content == "\n".join(lines[chunk.start_line - 1 : chunk.end_line])
    by_name = {c.name: c for c in analysis.chunks}

    login = by_name["login"]
    assert (login.start_line, login.end_line) == (9, 17)
    assert "def inner():" in login.content  # 嵌套函数包含在外层块中

    assert by_name["decorated_name"].start_line == next(
        i for i, line in enumerate(lines, 1) if "@property" in line
    )
    method = by_name["find"]
    assert lines[method.start_line - 1].strip() == "@staticmethod"
    assert by_name["UserService"].end_line == by_name["delete"].end_line


def test_module_chunk_covers_header_only(analysis):
    module = analysis.chunks[0]
    assert module.kind == KIND_MODULE
    assert module.qualified_name == "pkg.auth"
    assert "import os" in module.content and "TOKEN" in module.content
    assert "def login" not in module.content
    assert module.docstring == "Auth helpers."


def test_qualified_names_and_parents(analysis):
    by_name = {c.name: c for c in analysis.chunks}
    assert by_name["login"].qualified_name == "pkg.auth.login"
    assert by_name["UserService"].qualified_name == "pkg.auth.UserService"
    assert by_name["find"].qualified_name == "pkg.auth.UserService.find"
    assert by_name["find"].parent == "pkg.auth.UserService"
    assert by_name["login"].parent is None


def test_signatures(analysis):
    by_name = {c.name: c for c in analysis.chunks}
    login = json.loads(by_name["login"].signature)
    assert login == {
        "params": ["user: str", "password: str", "*args", "retry: int = 3", "**kwargs: Any"],
        "returns": "bool",
    }
    assert json.loads(by_name["UserService"].signature) == {"bases": ["Base"]}
    delete = json.loads(by_name["delete"].signature)
    assert delete["params"] == ["self", "/", "user_id", "*", "cascade = False"]


def test_imports_include_relative_levels(analysis):
    assert [(i.module, i.level) for i in analysis.imports] == [
        ("os", 0),
        ("typing", 0),
        ("json", 0),
        ("", 1),
        ("pkg", 2),
    ]
    assert all(i.line > 0 for i in analysis.imports)


def test_async_and_module_without_header():
    result = analyze_python("def f():\n    pass\n", "m")
    assert kinds(result) == [(KIND_FUNCTION, "f")]  # 没有模块头部，不产生 module 块


def test_empty_file_yields_no_chunks():
    assert analyze_python("", "m").chunks == []


def test_dispatch_python_ok_and_fallback_and_text():
    ok = parse_file("a.py", ".py", "def f():\n    pass\n", module_path="a", max_lines=80)
    assert (ok.parse_status, ok.lang, [c.name for c in ok.analysis.chunks]) == (
        PARSE_OK,
        "python",
        ["f"],
    )

    broken = parse_file("b.py", ".py", "def f(:\n  broken\n", module_path="b", max_lines=80)
    assert (broken.parse_status, broken.lang) == (PARSE_FALLBACK, "python")
    assert [c.kind for c in broken.analysis.chunks] == ["text"]
    assert broken.analysis.chunks[0].content == "def f(:\n  broken"  # 整个文件成为一个文本块

    weird = parse_file("c.py", ".py", "x = '\x00'", module_path="c", max_lines=80)
    assert weird.parse_status == PARSE_FALLBACK

    text = parse_file("d.md", ".md", "# Title\n", module_path="d", max_lines=80)
    assert (text.parse_status, text.lang) == (PARSE_TEXT, "text")


def test_original_source_is_syntactically_valid():
    # 守卫测试本身：样例必须是合法 Python，否则其他断言没有意义
    ast.parse(SAMPLE)
