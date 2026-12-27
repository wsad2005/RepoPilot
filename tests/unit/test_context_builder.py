"""上下文组装：预算控制、单个代码块截断、相邻文本块合并、渲染格式。"""

from __future__ import annotations

from repopilot.retrieval.context_builder import (
    MAX_BLOCK_CHARS,
    build_context,
    merge_adjacent_text_hits,
    render_context,
)
from repopilot.retrieval.types import SearchHit


def hit(
    chunk_id: int, content: str, *, kind="function", path="a.py", start=1, end=None
) -> SearchHit:
    return SearchHit(
        chunk_id=chunk_id,
        rel_path=path,
        kind=kind,
        name=f"sym{chunk_id}" if kind != "text" else None,
        qualified_name=None,
        start_line=start,
        end_line=end if end is not None else start,
        content=content,
        content_hash="h",
        docstring=None,
        score=1.0,
    )


def test_blocks_are_added_until_budget_is_used_up():
    blocks = build_context([hit(1, "a" * 100), hit(2, "b" * 100), hit(3, "c" * 100)], max_chars=250)
    assert [b.label for b in blocks] == ["C1", "C2"]
    assert [b.hit.chunk_id for b in blocks] == [1, 2]
    assert not any(b.truncated for b in blocks)


def test_first_block_is_always_kept_even_if_it_exceeds_budget():
    blocks = build_context([hit(1, "x" * 5000), hit(2, "y" * 10)], max_chars=1000)
    assert len(blocks) == 1
    assert blocks[0].truncated
    assert len(blocks[0].content) <= 1000 + len("\n… [代码过长，已截断]")
    assert blocks[0].content.startswith("xxx")


def test_oversized_block_is_cut_before_budgeting():
    blocks = build_context([hit(1, "z" * (MAX_BLOCK_CHARS + 500))], max_chars=10_000)
    assert blocks[0].truncated
    assert len(blocks[0].content) < MAX_BLOCK_CHARS + 100
    assert blocks[0].content.endswith("[代码过长，已截断]")


def test_adjacent_text_chunks_are_merged():
    first = hit(1, "line 1\nline 2", kind="text", path="README.md", start=1, end=2)
    second = hit(2, "line 3", kind="text", path="README.md", start=3, end=3)
    merged = merge_adjacent_text_hits([second, first])
    assert len(merged) == 1
    m = merged[0]
    assert (m.chunk_id, m.start_line, m.end_line) == (1, 1, 3)
    assert m.content == "line 1\nline 2\nline 3"


def test_non_adjacent_or_code_chunks_are_not_merged():
    gap = hit(1, "a", kind="text", start=1, end=2)
    far = hit(2, "b", kind="text", start=5, end=6)
    assert len(merge_adjacent_text_hits([gap, far])) == 2
    code_a = hit(3, "def a():", start=1, end=2)
    code_b = hit(4, "def b():", start=3, end=4)
    assert len(merge_adjacent_text_hits([code_a, code_b])) == 2
    other_file = hit(5, "c", kind="text", path="other.md", start=3, end=3)
    assert len(merge_adjacent_text_hits([gap, other_file])) == 2


def test_merged_block_that_no_longer_fits_gives_way_to_later_blocks():
    long_text = "x" * 300
    a = hit(1, long_text, kind="text", start=1, end=10)
    b = hit(2, long_text, kind="text", start=11, end=20)
    c = hit(3, "y" * 300, start=1, end=1)
    # a、b 合并后 600 字符，排在 c（300 字符）之后放不进 500 的预算，于是不再加入
    blocks = build_context([c, a, b], max_chars=500)
    assert [b.hit.chunk_id for b in blocks] == [3]


def test_oversized_first_block_is_truncated_instead_of_skipped():
    # 第一个代码块即使放不下预算也会被截断保留，保证模型至少有一条证据
    a = hit(1, "x" * 300, kind="text", start=1, end=10)
    b = hit(2, "x" * 300, kind="text", start=11, end=20)
    blocks = build_context([a, b], max_chars=500)
    assert len(blocks) == 1 and blocks[0].truncated
    assert (blocks[0].hit.start_line, blocks[0].hit.end_line) == (1, 20)


def test_render_uses_labels_locations_and_quadruple_fences():
    h = hit(7, "def f():\n    return 1", start=4, end=5)
    text = render_context(build_context([h], max_chars=10_000))
    assert text == "[C1] a.py:4-5 (function sym7)\n````\ndef f():\n    return 1\n````"


def test_render_of_empty_context_is_empty():
    assert render_context([]) == ""
