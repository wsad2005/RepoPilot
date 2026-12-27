"""问答服务的纯逻辑部分：历史裁剪、引用标签解析。"""

from __future__ import annotations

from repopilot.db.models import Message
from repopilot.retrieval.context_builder import ContextBlock
from repopilot.retrieval.types import SearchHit
from repopilot.services.chat_service import resolve_citations, select_history


def message(role: str, content: str) -> Message:
    return Message(role=role, content=content)


def block(label: str, path: str, start: int, end: int, chunk_id: int) -> ContextBlock:
    hit = SearchHit(
        chunk_id=chunk_id,
        rel_path=path,
        kind="function",
        name="f",
        qualified_name=None,
        start_line=start,
        end_line=end,
        content="pass",
        content_hash="h",
        docstring=None,
        score=1.0,
    )
    return ContextBlock(label=label, hit=hit, content="pass", truncated=False)


BLOCKS = [block("C1", "a.py", 3, 9, 11), block("C2", "b.py", 20, 25, 22)]


def test_all_history_fits_within_budget():
    history = [message("user", "q1"), message("assistant", "a1"), message("user", "q2")]
    assert [m.content for m in select_history(history, max_chars=100)] == ["q1", "a1", "q2"]


def test_history_keeps_latest_whole_turns_only():
    history = [
        message("user", "a" * 100),
        message("assistant", "b" * 100),
        message("user", "c" * 100),
        message("assistant", "d" * 100),
    ]
    selected = select_history(history, max_chars=250)
    # 预算只够最新的一问一答；不会只留答案而丢掉它对应的问题
    assert [m.content for m in selected] == ["c" * 100, "d" * 100]


def test_empty_budget_drops_all_history():
    history = [message("user", "q"), message("assistant", "a")]
    assert select_history(history, max_chars=0) == []


def test_trailing_user_message_is_kept_with_its_pair():
    # 进行中的一轮（已提问、尚未回答）不应被单独丢弃
    history = [message("user", "q1"), message("assistant", "a1"), message("user", "q2")]
    selected = select_history(history, max_chars=10_000)
    assert [m.content for m in selected] == ["q1", "a1", "q2"]


def test_citation_labels_are_replaced_by_real_locations():
    linked, citations, unknown = resolve_citations("见 [C1] 与 [C2]，再看 [C1]。", BLOCKS)
    assert linked == "见 [a.py:3-9] 与 [b.py:20-25]，再看 [a.py:3-9]。"
    assert [(c.label, c.chunk_id) for c in citations] == [("C1", 11), ("C2", 22)]
    assert unknown == []


def test_unknown_labels_are_reported_and_left_untouched():
    linked, citations, unknown = resolve_citations("见 [C9]。", BLOCKS)
    assert linked == "见 [C9]。"
    assert citations == [] and unknown == ["C9"]


def test_labels_inside_code_like_text_are_only_matched_with_c_prefix():
    # items[0] 是普通下标，不是引用
    linked, citations, unknown = resolve_citations("items[0] 和 x[C1]", BLOCKS)
    assert linked == "items[0] 和 x[a.py:3-9]"
    assert [c.label for c in citations] == ["C1"] and unknown == []


def test_text_without_citations_is_unchanged():
    linked, citations, unknown = resolve_citations("没有引用。", BLOCKS)
    assert linked == "没有引用。" and citations == [] and unknown == []
