"""文本切块与导入解析测试。"""

import pytest

from repopilot.indexing.import_resolver import resolve_import
from repopilot.indexing.python_parser import KIND_TEXT, ImportData
from repopilot.indexing.text_chunker import chunk_text


def test_chunks_do_not_overlap_and_cover_all_lines():
    lines = [f"line {i}" for i in range(1, 11)]
    chunks = chunk_text("\n".join(lines), max_lines=4)
    assert [(c.start_line, c.end_line) for c in chunks] == [(1, 4), (5, 8), (9, 10)]
    assert chunks[-1].content == "line 9\nline 10"
    assert all(c.kind == KIND_TEXT and c.name is None for c in chunks)


def test_empty_and_small_input():
    assert chunk_text("") == []
    assert chunk_text("a", max_lines=80)[0].end_line == 1
    with pytest.raises(ValueError):
        chunk_text("a", max_lines=0)


def test_crlf_is_normalised():
    assert chunk_text("a\r\nb", max_lines=10)[0].content == "a\nb"


INDEXED = {
    "app/__init__.py",
    "app/models.py",
    "app/sub/__init__.py",
    "app/sub/deep.py",
    "src/tool/cli.py",
    "main.py",
}


@pytest.mark.parametrize(
    ("module", "level", "from_path", "expected"),
    [
        ("app.models", 0, "main.py", "app/models.py"),  # 绝对导入
        ("app.sub.deep", 0, "main.py", "app/sub/deep.py"),
        ("app.sub", 0, "main.py", "app/sub/__init__.py"),  # 包 -> __init__.py
        ("tool.cli", 0, "main.py", "src/tool/cli.py"),  # src 布局
        ("os.path", 0, "main.py", None),  # 标准库
        ("fastapi", 0, "main.py", None),  # 第三方
        ("app.missing", 0, "main.py", None),
        ("", 1, "app/sub/deep.py", "app/sub/__init__.py"),  # from . import x
        ("deep", 1, "app/sub/deep.py", "app/sub/deep.py"),  # from .deep import x
        ("sub.deep", 1, "app/models.py", "app/sub/deep.py"),  # from .sub.deep import x
        ("models", 2, "app/sub/deep.py", "app/models.py"),  # from ..models import x
        ("", 2, "app/sub/deep.py", "app/__init__.py"),  # from .. import x
        ("x", 4, "app/models.py", None),  # 越过顶层包
    ],
)
def test_resolve_import(module, level, from_path, expected):
    assert resolve_import(ImportData(module, level, 1), from_path, INDEXED) == expected


def test_unindexed_target_is_unresolved():
    assert resolve_import(ImportData("app.models", 0, 1), "main.py", {"main.py"}) is None


@pytest.mark.parametrize(
    ("import_", "from_path", "expected"),
    [
        # from app import models：models 是子模块
        (ImportData("app", 0, 1, ("models",)), "main.py", "app/models.py"),
        # from app import User：User 不是文件，回退到包本身
        (ImportData("app", 0, 1, ("User",)), "main.py", "app/__init__.py"),
        # from . import deep：子模块优先于当前包的 __init__
        (ImportData("", 1, 1, ("deep",)), "app/sub/deep.py", "app/sub/deep.py"),
        (ImportData("", 1, 1, ("nothere",)), "app/sub/deep.py", "app/sub/__init__.py"),
        # from ..models import User：相对导入同样带名字
        (ImportData("models", 2, 1, ("User",)), "app/sub/deep.py", "app/models.py"),
    ],
)
def test_from_import_prefers_submodule(import_, from_path, expected):
    assert resolve_import(import_, from_path, INDEXED) == expected
