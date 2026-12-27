"""Diff 生成与换行处理的单元测试。"""

from __future__ import annotations

from repopilot.edit.diff_builder import (
    build_unified_diff,
    detect_newline,
    diff_stats,
    normalize_newlines,
    restore_newlines,
    split_lines,
)


def test_split_lines_keeps_line_endings_and_only_splits_on_newline():
    assert split_lines("") == []
    assert split_lines("a\nb\n") == ["a\n", "b\n"]
    assert split_lines("a\nb") == ["a\n", "b"]
    # 换页符、垂直制表符不是行边界（str.splitlines 会把它们当作行边界）
    assert split_lines("a\x0cb\nc") == ["a\x0cb\n", "c"]


def test_newline_detection_normalisation_and_restoration():
    assert detect_newline("a\r\nb\r\n") == "\r\n"
    assert detect_newline("a\nb") == "\n"
    assert normalize_newlines("a\r\nb\r\n") == "a\nb\n"
    assert restore_newlines("a\nb\n", "\r\n") == "a\r\nb\r\n"
    assert restore_newlines("a\nb\n", "\n") == "a\nb\n"


def test_unified_diff_has_git_style_headers_and_hunks():
    old = "def login():\n    return token\n\n\ndef logout():\n    pass\n"
    new = "def login():\n    return issue_token()\n\n\ndef logout():\n    pass\n"
    diff = build_unified_diff(old, new, "shop/auth.py")
    lines = diff.splitlines()
    assert lines[0] == "--- a/shop/auth.py"
    assert lines[1] == "+++ b/shop/auth.py"
    assert lines[2].startswith("@@")
    assert "-    return token" in lines
    assert "+    return issue_token()" in lines
    # 上下文行保留
    assert " def login():" in lines
    stats = diff_stats(diff)
    assert (stats.added, stats.removed) == (1, 1)


def test_diff_stats_ignore_headers_and_handle_no_trailing_newline():
    diff = build_unified_diff("a\nb", "a\nc", "f.txt")
    # 两条末尾没有换行的行各自带标记，不会连成一行
    assert diff.endswith("-b\n\\ No newline at end of file\n+c\n\\ No newline at end of file\n")
    stats = diff_stats(diff)
    assert (stats.added, stats.removed) == (1, 1)
    # 文件头行即使以 --- / +++ 开头也不会被计入
    assert diff_stats("--- a/x\n+++ b/x\n+---\n-+++\n").added == 1


def test_identical_content_produces_empty_diff():
    assert build_unified_diff("x\n", "x\n", "x.py") == ""
    assert diff_stats("").added == 0
